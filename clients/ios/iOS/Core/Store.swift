import Foundation

/// 本机存的录音段、静音滤除统计和到访记录：一个 JSON 文件，原音缓存在 Recordings 目录。
@MainActor
final class Store: ObservableObject {
    @Published private(set) var segments: [Segment] = []
    @Published private(set) var visits: [Visit] = []
    @Published private(set) var dailyFilteredSilence: [String: Int] = [:]

    let root: URL
    let recordingsDir: URL
    private var dbURL: URL { root.appendingPathComponent("store.json") }

    private struct Snapshot: Codable {
        var segments: [Segment]
        var visits: [Visit]
        var dailyFilteredSilence: [String: Int]?
    }

    init(root: URL? = nil) {
        let base = root ?? FileManager.default.urls(for: .applicationSupportDirectory, in: .userDomainMask)[0].appendingPathComponent("Hibi")
        self.root = base
        self.recordingsDir = base.appendingPathComponent("Recordings")
        try? FileManager.default.createDirectory(at: recordingsDir, withIntermediateDirectories: true)
        load()
    }

    func load() {
        guard let data = try? Data(contentsOf: dbURL),
              let snap = try? JSONDecoder().decode(Snapshot.self, from: data) else { return }
        segments = snap.segments
        visits = snap.visits
        dailyFilteredSilence = snap.dailyFilteredSilence ?? [:]
    }

    private func save() {
        let snap = Snapshot(segments: segments, visits: visits, dailyFilteredSilence: dailyFilteredSilence)
        guard let data = try? JSONEncoder().encode(snap) else { return }
        try? data.write(to: dbURL, options: [.atomic, .completeFileProtectionUntilFirstUserAuthentication])
    }

    func audioURL(_ s: Segment) -> URL { recordingsDir.appendingPathComponent(s.fileName) }

    func add(_ s: Segment) {
        if let i = segments.firstIndex(where: { $0.id == s.id }) {
            segments[i] = s
        } else {
            segments.append(s)
            segments.sort { $0.startedAt < $1.startedAt }
        }
        save()
    }

    func update(segment id: String, _ change: (inout Segment) -> Void) {
        guard let i = segments.firstIndex(where: { $0.id == id }) else { return }
        change(&segments[i])
        save()
    }

    /// 离线 VAD 判定为纯静音/无人声：计入当日静音滤除数 +1，立即删除空音频并标为已完成。
    /// 若用户在此期间已对该段打星标，则严禁误删原音文件，改为标为已检查等待上传。
    func markFilteredSilence(segmentID: String, tz: TimeZone = .current) {
        guard let i = segments.firstIndex(where: { $0.id == segmentID }) else { return }
        if segments[i].flagged {
            segments[i].vadChecked = true
            segments[i].filteredOut = false
            segments[i].lastError = nil
            save()
            return
        }
        let url = audioURL(segments[i])
        try? FileManager.default.removeItem(at: url)
        let day = TimeFmt.day(segments[i].startedAt, tz: tz)
        if !segments[i].filteredOut {
            dailyFilteredSilence[day, default: 0] += 1
        }
        segments[i].vadChecked = true
        segments[i].filteredOut = true
        segments[i].audioDeleted = true
        segments[i].lastError = nil
        save()
    }

    func markAudioUploaded(segmentID: String, version: Int, archivedToDrive: Bool) {
        guard let i = segments.firstIndex(where: { $0.id == segmentID }) else { return }
        segments[i].vadChecked = true
        segments[i].filteredOut = false
        segments[i].uploadedVersion = max(segments[i].uploadedVersion, version)
        segments[i].archivedToDrive = segments[i].archivedToDrive || archivedToDrive
        segments[i].uploadFailures = 0
        segments[i].lastError = nil
        save()
    }

    func filteredSilenceCount(on day: Date = Date(), tz: TimeZone = .current) -> Int {
        dailyFilteredSilence[TimeFmt.day(day, tz: tz)] ?? 0
    }

    func upsert(visit v: Visit) {
        if let i = visits.firstIndex(where: { $0.id == v.id }) {
            var merged = v
            merged.version = visits[i].version + 1
            merged.uploadedVersion = visits[i].uploadedVersion
            if merged.name.isEmpty { merged.name = visits[i].name }
            if merged.area.isEmpty { merged.area = visits[i].area }
            if merged.departedAt == nil { merged.departedAt = visits[i].departedAt }
            visits[i] = merged
        } else {
            visits.append(v)
            visits.sort { $0.arrivedAt < $1.arrivedAt }
        }
        save()
    }

    func markUploaded(segments ids: [String: Int], visits vids: [String: Int]) {
        for i in segments.indices { if let v = ids[segments[i].id] { segments[i].uploadedVersion = max(segments[i].uploadedVersion, v) } }
        for i in visits.indices { if let v = vids[visits[i].id] { visits[i].uploadedVersion = max(visits[i].uploadedVersion, v) } }
        save()
    }

    /// 已经上传成功的原音文件，在手机本地保留 keepDays 天后自动过期清理。
    func pruneAudio(keepDays: Int, now: Date = Date()) {
        guard keepDays > 0 else { return }
        let cutoff = now.addingTimeInterval(-Double(keepDays) * 86400)
        var changed = false
        for i in segments.indices where !segments[i].audioDeleted
            && segments[i].endedAt < cutoff
            && (segments[i].isSilent || segments[i].uploaded) {
            try? FileManager.default.removeItem(at: audioURL(segments[i]))
            segments[i].audioDeleted = true
            changed = true
        }
        if changed { save() }
    }
}
