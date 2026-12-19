import Foundation
import Observation

struct DownloadTaskState: Identifiable, Equatable, Sendable {
    let song: Song
    let tier: AudioCacheTier
    var isFailed: Bool = false
    var errorMessage: String? = nil
    var id: String { song.id }
}

@MainActor
@Observable
final class AudioCacheManager {
    private let db: LibraryDatabase
    let directory: URL
    private let resolveTarget: (Song, StreamProfile) async throws -> StreamTarget
    private let fetchFile: (StreamTarget) async throws -> (URL, HTTPURLResponse)

    private(set) var cachedSongIDs: Set<String> = []
    private(set) var pinnedSongIDs: Set<String> = []
    private(set) var summary = StorageSummary(pinnedBytes: 0, pinnedCount: 0, autoBytes: 0, autoCount: 0)
    private(set) var activeDownloads: [DownloadTaskState] = []
    private(set) var pendingQueue: [DownloadTaskState] = []
    private(set) var failedDownloads: [DownloadTaskState] = []
    private(set) var isPaused = false

    var maxBudgetGB: Int {
        didSet {
            db.setMeta("cache_budget_gb", value: String(maxBudgetGB))
            trimAutoCache()
        }
    }
    var wifiOnlyDownloads: Bool {
        didSet {
            db.setMeta("wifi_only_downloads", value: wifiOnlyDownloads ? "1" : "0")
            if wifiOnlyDownloads && !currentNetwork.isUnmetered {
                suspendActiveDownloadsForPolicy()
            } else if !wifiOnlyDownloads && !isPaused && currentNetwork.isOnline {
                pumpQueue()
            }
        }
    }
    var autoPinFavorites: Bool {
        didSet { db.setMeta("auto_pin_favorites", value: autoPinFavorites ? "1" : "0") }
    }

    static let budgetOptionsGB: [Int] = [2, 5, 10, 20, 50]

    @ObservationIgnored var protectedSongIDs: Set<String> = []
    @ObservationIgnored var protectedSongID: String? {
        get { protectedSongIDs.first }
        set {
            if let newValue, !newValue.isEmpty {
                protectedSongIDs = [newValue]
            } else {
                protectedSongIDs.removeAll()
            }
        }
    }
    @ObservationIgnored private var recordsBySongID: [String: [CachedAudioRecord]] = [:]
    @ObservationIgnored private var runningTasks: [String: Task<Void, Never>] = [:]
    @ObservationIgnored private var runningTokens: [String: UUID] = [:]
    @ObservationIgnored private var runningDesiredTier: [String: AudioCacheTier] = [:]
    @ObservationIgnored private var attemptedFullUpgradeIDs: Set<String> = []
    @ObservationIgnored private var bypassWifiOnlyIDs: Set<String> = []
    @ObservationIgnored private var currentNetwork: NetworkKind = .unknown
    @ObservationIgnored private let maxConcurrent = 2
    private static let pendingPinnedMetaKey = "pending_pinned_downloads_v1"

    init(
        db: LibraryDatabase,
        directory: URL = AudioCacheManager.defaultDirectory(),
        resolveTarget: @escaping (Song, StreamProfile) async throws -> StreamTarget,
        fetchFile: @escaping (StreamTarget) async throws -> (URL, HTTPURLResponse)
    ) {
        self.db = db
        self.directory = directory
        self.resolveTarget = resolveTarget
        self.fetchFile = fetchFile
        self.maxBudgetGB = Int(db.meta("cache_budget_gb") ?? "") ?? 10
        self.wifiOnlyDownloads = (db.meta("wifi_only_downloads") ?? "1") != "0"
        self.autoPinFavorites = (db.meta("auto_pin_favorites") ?? "1") != "0"
        Self.ensureDirectory(directory)
        reloadIndex()
        restorePendingPinnedQueue()
    }

    nonisolated static func defaultDirectory() -> URL {
        let appSupport = FileManager.default.urls(for: .applicationSupportDirectory, in: .userDomainMask)[0]
        return appSupport.appending(components: "Yinqi", "Audio")
    }

    private static func ensureDirectory(_ url: URL) {
        try? FileManager.default.createDirectory(at: url, withIntermediateDirectories: true)
        var values = URLResourceValues()
        values.isExcludedFromBackup = true
        var mutable = url
        try? mutable.setResourceValues(values)
    }

    func updateNetwork(_ network: NetworkKind) {
        currentNetwork = network
        let allowDownloads = network.isOnline && (!wifiOnlyDownloads || network.isUnmetered)
        if !allowDownloads {
            suspendActiveDownloadsForPolicy()
            return
        }
        if !isPaused {
            pumpQueue()
        }
    }

    private func suspendActiveDownloadsForPolicy() {
        guard !runningTasks.isEmpty else { return }
        let activeCopy = activeDownloads
        for (_, task) in runningTasks { task.cancel() }
        runningTasks.removeAll()
        runningTokens.removeAll()
        runningDesiredTier.removeAll()
        activeDownloads.removeAll()
        for item in activeCopy.reversed() {
            if !pendingQueue.contains(where: { $0.song.id == item.song.id }) {
                pendingQueue.insert(item, at: 0)
            }
        }
        persistPendingPinnedQueue()
    }

    func reloadIndex() {
        let allRecords = db.allAudioCacheRecords()
        var grouped: [String: [CachedAudioRecord]] = [:]
        grouped.reserveCapacity(allRecords.count)
        var cached: Set<String> = []
        var pinned: Set<String> = []
        var pinnedBytes: Int64 = 0
        var pinnedCount = 0
        var autoBytes: Int64 = 0
        var autoCount = 0
        for rec in allRecords {
            grouped[rec.songID, default: []].append(rec)
            cached.insert(rec.songID)
            if rec.tier == .pinned {
                pinned.insert(rec.songID)
                pinnedBytes += rec.bytes
                pinnedCount += 1
            } else {
                autoBytes += rec.bytes
                autoCount += 1
            }
        }
        recordsBySongID = grouped
        cachedSongIDs = cached
        pinnedSongIDs = pinned
        summary = StorageSummary(
            pinnedBytes: pinnedBytes,
            pinnedCount: pinnedCount,
            autoBytes: autoBytes,
            autoCount: autoCount
        )
    }

    func isCached(_ songID: String) -> Bool { cachedSongIDs.contains(songID) }
    func isPinned(_ songID: String) -> Bool { pinnedSongIDs.contains(songID) }

    /// Local-first playback lookup with Wi-Fi quality upgrade rule:
    /// - Offline: return any cached file (full quality preferred over saver).
    /// - Cellular/expensive: return local full quality if present (zero data!), else local saver.
    /// - Wi-Fi/wired: return local full quality; if only saver exists, return nil so Wi-Fi upgrades to full quality
    ///   (and deletes the stale saver copy atomically upon completion).
    func hasLocalTarget(for song: Song, network: NetworkKind) -> Bool {
        localTarget(for: song, network: network, touch: false) != nil
    }

    func localTarget(for song: Song, network: NetworkKind, touch: Bool = true) -> StreamTarget? {
        let records = validRecords(for: song)
        guard !records.isEmpty else { return nil }
        let full = records.first { $0.variant.isFullQuality }
        let saver = records.first { $0.variant == .saver }

        let chosen: CachedAudioRecord?
        switch network {
        case .offline:
            chosen = full ?? saver
        case .cellular, .expensive:
            chosen = full ?? saver
        default:
            chosen = full
        }
        guard let record = chosen else { return nil }
        if touch {
            db.touchAudioCacheAsync(songID: record.songID, variant: record.variant)
        }
        let url = directory.appending(component: record.fileName)
        return StreamTarget(url: url, source: .local, variant: record.variant, profile: network.profile, resolutionMS: 0)
    }

    /// Any valid cached file regardless of network (fallback when online resolution fails).
    func fallbackLocalTarget(for song: Song) -> StreamTarget? {
        localTarget(for: song, network: .offline)
    }

    func scheduleAutoCache(for song: Song, network: NetworkKind) {
        guard network.isOnline else { return }
        if wifiOnlyDownloads && !network.isUnmetered { return }
        if hasLocalTarget(for: song, network: network) { return }
        enqueue(songs: [song], tier: .auto, respectWifiOnly: true)
    }

    func prefetchUpcoming(_ songs: [Song], network: NetworkKind) {
        guard network.isOnline else { return }
        if wifiOnlyDownloads && !network.isUnmetered { return }
        let needed = songs.prefix(2).filter { !hasLocalTarget(for: $0, network: network) }
        guard !needed.isEmpty else { return }
        enqueue(songs: Array(needed), tier: .auto, respectWifiOnly: true)
    }

    func pinDownloads(_ songs: [Song]) {
        // Already cached songs can be promoted to pinned immediately without re-downloading.
        var toFetch: [Song] = []
        for song in songs {
            let valid = validRecords(for: song)
            if valid.contains(where: { $0.variant.isFullQuality }) {
                db.setAudioCacheTier(songID: song.id, tier: .pinned)
            } else {
                toFetch.append(song)
            }
        }
        reloadIndex()
        enqueue(songs: toFetch, tier: .pinned, respectWifiOnly: true)
    }

    func syncAutoPinFavorites(_ favorites: [Song], network: NetworkKind) {
        guard autoPinFavorites, network.isUnmetered else { return }
        let missing = favorites.filter { !isPinned($0.id) }
        guard !missing.isEmpty else { return }
        pinDownloads(missing)
    }

    func removeDownload(songID: String) {
        runningTasks[songID]?.cancel()
        runningTasks.removeValue(forKey: songID)
        runningTokens.removeValue(forKey: songID)
        runningDesiredTier.removeValue(forKey: songID)
        activeDownloads.removeAll { $0.song.id == songID }
        pendingQueue.removeAll { $0.song.id == songID }
        failedDownloads.removeAll { $0.song.id == songID }
        attemptedFullUpgradeIDs.remove(songID)
        persistPendingPinnedQueue()
        for record in db.audioCacheRecords(songID: songID) {
            try? FileManager.default.removeItem(at: directory.appending(component: record.fileName))
            db.deleteAudioCache(songID: record.songID, variant: record.variant)
        }
        reloadIndex()
    }

    func clearAutoCache() {
        for record in db.evictableAutoCache() {
            if protectedSongIDs.contains(record.songID) || runningTasks[record.songID] != nil { continue }
            try? FileManager.default.removeItem(at: directory.appending(component: record.fileName))
            db.deleteAudioCache(songID: record.songID, variant: record.variant)
        }
        reloadIndex()
    }

    /// Cancels all downloads and removes all cached audio files on explicit sign-out.
    func clearAllCachedAudio() {
        for (_, task) in runningTasks { task.cancel() }
        runningTasks.removeAll()
        runningTokens.removeAll()
        runningDesiredTier.removeAll()
        bypassWifiOnlyIDs.removeAll()
        attemptedFullUpgradeIDs.removeAll()
        activeDownloads.removeAll()
        pendingQueue.removeAll()
        failedDownloads.removeAll()
        protectedSongIDs.removeAll()
        db.setMeta(Self.pendingPinnedMetaKey, value: "")
        if let entries = try? FileManager.default.contentsOfDirectory(at: directory, includingPropertiesForKeys: nil) {
            for url in entries {
                try? FileManager.default.removeItem(at: url)
            }
        }
        for songID in cachedSongIDs {
            for record in db.audioCacheRecords(songID: songID) {
                db.deleteAudioCache(songID: record.songID, variant: record.variant)
            }
        }
        reloadIndex()
    }

    func pauseAll() {
        isPaused = true
        for (_, task) in runningTasks { task.cancel() }
        runningTasks.removeAll()
        runningTokens.removeAll()
        runningDesiredTier.removeAll()
        pendingQueue.insert(contentsOf: activeDownloads, at: 0)
        activeDownloads.removeAll()
    }

    func resumeAll() {
        isPaused = false
        pumpQueue()
    }

    func retryDownload(_ song: Song) {
        failedDownloads.removeAll { $0.song.id == song.id }
        enqueue(songs: [song], tier: .pinned, respectWifiOnly: false)
    }

    func retryFailedDownloads() {
        let toRetry = failedDownloads.map(\.song)
        guard !toRetry.isEmpty else { return }
        failedDownloads.removeAll()
        enqueue(songs: toRetry, tier: .pinned, respectWifiOnly: false)
    }

    #if DEBUG
    /// 测试注入入口：生产路径只能通过真实下载失败累积。
    func injectFailedDownloadsForTesting(_ items: [DownloadTaskState]) {
        failedDownloads = items
    }
    #endif

    func clearFailedDownloads() {
        failedDownloads.removeAll()
    }

    func trimAutoCache() {
        let budgetBytes = Int64(max(1, maxBudgetGB)) * 1_073_741_824
        var current = db.storageSummary().totalBytes
        guard current > budgetBytes else { return }
        var evictedAny = false
        for record in db.evictableAutoCache() {
            guard current > budgetBytes else { break }
            if protectedSongIDs.contains(record.songID) || runningTasks[record.songID] != nil { continue }
            try? FileManager.default.removeItem(at: directory.appending(component: record.fileName))
            db.deleteAudioCache(songID: record.songID, variant: record.variant)
            current -= record.bytes
            evictedAny = true
        }
        if evictedAny {
            reloadIndex()
        }
    }

    /// Direct store helper for unit tests & verified file commits.
    func commitDownloadedFile(
        from tempURL: URL,
        song: Song,
        variant: StreamVariant,
        tier: AudioCacheTier,
        mimeType: String? = nil
    ) throws {
        Self.ensureDirectory(directory)
        if let mime = mimeType?.lowercased(), !mime.isEmpty {
            if mime.hasPrefix("text/") || mime.contains("json") || mime.contains("xml") || mime.contains("html") {
                try? FileManager.default.removeItem(at: tempURL)
                throw NSError(domain: "YinqiAudioCache", code: 1, userInfo: [NSLocalizedDescriptionKey: "Non-audio response: \(mime)"])
            }
        }
        let tempBytes = Int64((try? tempURL.resourceValues(forKeys: [.fileSizeKey]).fileSize) ?? 0)
        // Reject 0-byte or truncated error bodies (allow small synthetic fixtures only when no mimeType was supplied in unit tests)
        if mimeType != nil && tempBytes < 4096 {
            try? FileManager.default.removeItem(at: tempURL)
            throw NSError(domain: "YinqiAudioCache", code: 2, userInfo: [NSLocalizedDescriptionKey: "Downloaded audio too small (\(tempBytes)B)"])
        }
        let sniffed = Self.sniffAudioContainer(at: tempURL)
        if sniffed == .notAudio || sniffed == .ogg {
            try? FileManager.default.removeItem(at: tempURL)
            throw NSError(domain: "YinqiAudioCache", code: 3, userInfo: [NSLocalizedDescriptionKey: "Downloaded payload is non-audio or unsupported iOS container"])
        }

        let ext = sniffed.fileExtension ?? Self.fileExtension(for: song, variant: variant, mimeType: mimeType)
        if ext == "ogg" || ext == "opus" || ext == "audio" {
            try? FileManager.default.removeItem(at: tempURL)
            throw NSError(domain: "YinqiAudioCache", code: 4, userInfo: [NSLocalizedDescriptionKey: "Unsupported iOS local audio extension: \(ext)"])
        }
        let safeID = song.id.replacingOccurrences(of: "/", with: "_").replacingOccurrences(of: ":", with: "_")
        let sizeKey = song.size ?? 0
        let fileName = "\(safeID)_\(sizeKey)_\(variant.rawValue).\(ext)"
        let destination = directory.appending(component: fileName)

        let fm = FileManager.default
        if fm.fileExists(atPath: destination.path) { try? fm.removeItem(at: destination) }
        try fm.moveItem(at: tempURL, to: destination)
        let bytes = Int64((try? destination.resourceValues(forKeys: [.fileSizeKey]).fileSize) ?? 0)
        let now = Date()
        let record = CachedAudioRecord(
            songID: song.id, fileSize: sizeKey, variant: variant, tier: tier,
            fileName: fileName, bytes: bytes, accessedAt: now, createdAt: now
        )
        try db.upsertAudioCache(record)

        // Wi-Fi full-quality upgrade: atomically prune any older saver copy of the same song.
        if variant.isFullQuality {
            for old in db.audioCacheRecords(songID: song.id) where old.variant == .saver {
                try? fm.removeItem(at: directory.appending(component: old.fileName))
                db.deleteAudioCache(songID: old.songID, variant: .saver)
            }
        }
        trimAutoCache()
        reloadIndex()
    }

    private func enqueue(songs: [Song], tier: AudioCacheTier, respectWifiOnly: Bool) {
        for song in songs {
            failedDownloads.removeAll { $0.song.id == song.id }
            if !respectWifiOnly {
                bypassWifiOnlyIDs.insert(song.id)
            }
            if runningTasks[song.id] != nil {
                if tier == .pinned {
                    runningDesiredTier[song.id] = .pinned
                    if let activeIdx = activeDownloads.firstIndex(where: { $0.song.id == song.id }) {
                        activeDownloads[activeIdx] = DownloadTaskState(song: song, tier: .pinned)
                    }
                }
                continue
            }
            if let idx = pendingQueue.firstIndex(where: { $0.song.id == song.id }) {
                if tier == .pinned { pendingQueue[idx] = DownloadTaskState(song: song, tier: .pinned) }
                continue
            }
            let item = DownloadTaskState(song: song, tier: tier)
            if tier == .pinned { pendingQueue.insert(item, at: 0) } else { pendingQueue.append(item) }
        }
        persistPendingPinnedQueue()
        if !isPaused && (!respectWifiOnly || !wifiOnlyDownloads || currentNetwork.isUnmetered) {
            pumpQueue()
        }
    }

    private func persistPendingPinnedQueue() {
        let pinnedSongs = (activeDownloads + pendingQueue)
            .filter { $0.tier == .pinned }
            .map(\.song)
        var seen = Set<String>()
        let unique = pinnedSongs.filter { seen.insert($0.id).inserted }
        if unique.isEmpty {
            db.setMeta(Self.pendingPinnedMetaKey, value: "")
            return
        }
        if let data = try? JSONEncoder().encode(unique),
           let json = String(data: data, encoding: .utf8) {
            db.setMeta(Self.pendingPinnedMetaKey, value: json)
        }
    }

    private func restorePendingPinnedQueue() {
        guard let raw = db.meta(Self.pendingPinnedMetaKey), !raw.isEmpty,
              let data = raw.data(using: .utf8),
              let saved = try? JSONDecoder().decode([Song].self, from: data),
              !saved.isEmpty else { return }
        let needed = saved.filter { !isPinned($0.id) }
        pendingQueue = needed.map { DownloadTaskState(song: $0, tier: .pinned) }
        if needed.count != saved.count {
            persistPendingPinnedQueue()
        }
    }

    private func pumpQueue() {
        guard !isPaused, currentNetwork.isOnline else { return }
        while runningTasks.count < maxConcurrent, !pendingQueue.isEmpty {
            let nextIndex = pendingQueue.firstIndex { item in
                !wifiOnlyDownloads || currentNetwork.isUnmetered || bypassWifiOnlyIDs.contains(item.song.id)
            }
            guard let idx = nextIndex else { break }
            let item = pendingQueue.remove(at: idx)
            bypassWifiOnlyIDs.remove(item.song.id)
            activeDownloads.append(item)
            let token = UUID()
            runningTokens[item.song.id] = token
            runningDesiredTier[item.song.id] = item.tier
            let profile: StreamProfile = item.tier == .pinned ? .ios : currentNetwork.profile
            runningTasks[item.song.id] = Task { [weak self] in
                await self?.performDownload(item, profile: profile, token: token)
            }
        }
    }

    private func performDownload(_ item: DownloadTaskState, profile: StreamProfile, token: UUID) async {
        var upgradeFullQualityAfterFinish = false
        defer {
            if runningTokens[item.song.id] == token {
                let desired = runningDesiredTier.removeValue(forKey: item.song.id) ?? item.tier
                runningTokens.removeValue(forKey: item.song.id)
                runningTasks.removeValue(forKey: item.song.id)
                activeDownloads.removeAll { $0.song.id == item.song.id }
                if upgradeFullQualityAfterFinish && desired == .pinned {
                    pendingQueue.insert(DownloadTaskState(song: item.song, tier: .pinned), at: 0)
                }
                persistPendingPinnedQueue()
            }
            pumpQueue()
        }
        var fetchedTempURL: URL?
        do {
            let target = try await resolveTarget(item.song, profile)
            try Task.checkCancellation()
            let (tempURL, response) = try await fetchFile(target)
            fetchedTempURL = tempURL
            try Task.checkCancellation()
            let mime = response.value(forHTTPHeaderField: "Content-Type") ?? response.mimeType
            let effectiveTier = runningDesiredTier[item.song.id] ?? item.tier
            try commitDownloadedFile(from: tempURL, song: item.song, variant: target.variant, tier: effectiveTier, mimeType: mime)
            fetchedTempURL = nil
            if effectiveTier == .pinned && !target.variant.isFullQuality && attemptedFullUpgradeIDs.insert(item.song.id).inserted {
                upgradeFullQualityAfterFinish = true
            }
        } catch {
            if let fetchedTempURL {
                try? FileManager.default.removeItem(at: fetchedTempURL)
            }
            let isCancelled = Task.isCancelled
                || error is CancellationError
                || (error as? URLError)?.code == .cancelled
                || runningTokens[item.song.id] != token
            guard !isCancelled else { return }
            let effectiveTier = runningDesiredTier[item.song.id] ?? item.tier
            if effectiveTier == .pinned, !failedDownloads.contains(where: { $0.song.id == item.song.id }) {
                let reason = Self.readableFailureReason(for: error)
                failedDownloads.append(DownloadTaskState(song: item.song, tier: .pinned, isFailed: true, errorMessage: reason))
            }
        }
    }

    nonisolated static func readableFailureReason(for error: Error) -> String {
        if let httpErr = error as? MusicHTTPError {
            switch httpErr {
            case .noSession:
                return "登录已失效，请重新登录"
            case .status(let code):
                switch code {
                case 401, 403: return "没有下载权限 (HTTP \(code))"
                case 404: return "服务端音频文件不存在 (404)"
                case 429: return "请求过于频繁，请稍后重试 (429)"
                case 500...599: return "服务器暂时繁忙 (HTTP \(code))"
                default: return "服务器返回错误 (HTTP \(code))"
                }
            case .invalidResponse, .invalidRedirect:
                return "服务器响应无效"
            }
        }
        if let urlErr = error as? URLError {
            switch urlErr.code {
            case .notConnectedToInternet, .dataNotAllowed:
                return "当前无网络连接"
            case .timedOut:
                return "下载超时，请稍后重试"
            case .networkConnectionLost:
                return "网络连接中断"
            case .cannotFindHost, .cannotConnectToHost, .dnsLookupFailed:
                return "无法连接到箱庭服务器"
            case .secureConnectionFailed, .serverCertificateUntrusted:
                return "安全连接校验失败"
            default:
                break
            }
        }
        let nsErr = error as NSError
        if nsErr.domain == "YinqiAudioCache" {
            switch nsErr.code {
            case 1: return "返回内容不是有效音频"
            case 2: return "音频文件不完整或过小"
            case 3, 4: return "不支持的音频封装格式"
            default: break
            }
        }
        if nsErr.domain == NSCocoaErrorDomain && nsErr.code == NSFileWriteOutOfSpaceError {
            return "本机磁盘空间不足"
        }
        let desc = error.localizedDescription.trimmingCharacters(in: .whitespacesAndNewlines)
        return desc.isEmpty ? "下载未能完成，请稍后重试" : desc
    }

    private func validRecords(for song: Song) -> [CachedAudioRecord] {
        let records = recordsBySongID[song.id] ?? []
        guard !records.isEmpty else { return [] }
        var valid: [CachedAudioRecord] = []
        var didPurge = false
        for record in records {
            if let knownSize = song.size, knownSize > 0, record.fileSize > 0, record.fileSize != knownSize {
                // Server replaced the audio file; invalidate stale cache entry.
                try? FileManager.default.removeItem(at: directory.appending(component: record.fileName))
                db.deleteAudioCache(songID: record.songID, variant: record.variant)
                didPurge = true
                continue
            }
            let fileURL = directory.appending(component: record.fileName)
            let path = fileURL.path
            let diskSize = (try? fileURL.resourceValues(forKeys: [.fileSizeKey]).fileSize) ?? 0
            let ext = fileURL.pathExtension.lowercased()
            let hasBadExtension = ext.isEmpty || ext == "audio" || ext == "ogg" || ext == "opus"
            if FileManager.default.fileExists(atPath: path), diskSize > 0, !hasBadExtension {
                valid.append(record)
            } else {
                try? FileManager.default.removeItem(at: fileURL)
                db.deleteAudioCache(songID: record.songID, variant: record.variant)
                didPurge = true
            }
        }
        if didPurge {
            reloadIndex()
        }
        return valid
    }

    private enum SniffedAudio: Equatable {
        case flac, m4a, mp3, wav, ogg, unknown, notAudio

        var fileExtension: String? {
            switch self {
            case .flac: "flac"
            case .m4a: "m4a"
            case .mp3: "mp3"
            case .wav: "wav"
            case .ogg: "ogg"
            case .unknown, .notAudio: nil
            }
        }
    }

    /// Inspects the first 16 bytes of a downloaded file so AVURLAsset always gets the true container extension
    /// (preventing -11828 failures when server headers or catalog suffixes disagree) and rejects HTML/JSON error bodies.
    private static func sniffAudioContainer(at url: URL) -> SniffedAudio {
        guard let handle = try? FileHandle(forReadingFrom: url) else { return .unknown }
        defer { try? handle.close() }
        guard let head = try? handle.read(upToCount: 16), head.count >= 4 else { return .unknown }
        let b = [UInt8](head)
        // fLaC
        if b[0] == 0x66 && b[1] == 0x4C && b[2] == 0x61 && b[3] == 0x43 { return .flac }
        // ISO BMFF / MP4 / M4A ("ftyp" at offset 4)
        if b.count >= 8 && b[4] == 0x66 && b[5] == 0x74 && b[6] == 0x79 && b[7] == 0x70 { return .m4a }
        // MP3 ID3 tag or MPEG frame sync
        if (b[0] == 0x49 && b[1] == 0x44 && b[2] == 0x33) || (b[0] == 0xFF && (b[1] & 0xE0) == 0xE0) { return .mp3 }
        // WAV / RIFF
        if b[0] == 0x52 && b[1] == 0x49 && b[2] == 0x46 && b[3] == 0x46 { return .wav }
        // Ogg
        if b[0] == 0x4F && b[1] == 0x67 && b[2] == 0x67 && b[3] == 0x53 { return .ogg }
        // Reject obvious HTML / XML / JSON error bodies (skipping leading whitespace)
        if let firstNonWS = b.first(where: { $0 != 0x20 && $0 != 0x09 && $0 != 0x0A && $0 != 0x0D }) {
            if firstNonWS == 0x3C /* '<' */ || firstNonWS == 0x7B /* '{' */ || firstNonWS == 0x5B /* '[' */ {
                return .notAudio
            }
        }
        return .unknown
    }

    private static func fileExtension(for song: Song, variant: StreamVariant, mimeType: String? = nil) -> String {
        if let mime = mimeType?.lowercased().split(separator: ";").first.map(String.init)?.trimmingCharacters(in: .whitespaces) {
            switch mime {
            case "audio/mp4", "audio/x-m4a", "audio/aac", "audio/aacp": return "m4a"
            case "audio/flac", "audio/x-flac": return "flac"
            case "audio/mpeg", "audio/mp3": return "mp3"
            case "audio/wav", "audio/x-wav": return "wav"
            case "audio/ogg", "audio/opus": return "ogg"
            case "audio/alac": return "m4a"
            default: break
            }
        }
        switch variant {
        case .apple, .saver: return "m4a"
        case .original:
            let fmt = song.format.lowercased()
            return fmt.isEmpty ? "m4a" : fmt
        }
    }
}
