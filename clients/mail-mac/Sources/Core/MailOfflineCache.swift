import CryptoKit
import Foundation

/// 同步原子本地草稿落盘器：确保写信窗关闭 / onDisappear / 断网时立即安全落盘不丢字。
final class MailLocalDraftStorage: @unchecked Sendable {
    static let shared = MailLocalDraftStorage()

    private let draftsDir: URL
    private let lock = NSLock()
    private let encoder = JSONEncoder()
    private let decoder = JSONDecoder()

    init(rootURL: URL? = nil) {
        let root: URL
        if let rootURL {
            root = rootURL
        } else {
            let appSupport = FileManager.default.urls(for: .applicationSupportDirectory, in: .userDomainMask).first
                ?? FileManager.default.temporaryDirectory
            root = appSupport.appendingPathComponent("org.hakoniwa.mail/Cache", isDirectory: true)
        }
        self.draftsDir = root.appendingPathComponent("drafts", isDirectory: true)
        try? FileManager.default.createDirectory(at: draftsDir, withIntermediateDirectories: true)
    }

    private func fileURL(for key: String) -> URL {
        let digest = SHA256.hash(data: Data(key.utf8))
        let name = digest.map { String(format: "%02x", $0) }.joined() + ".json"
        return draftsDir.appendingPathComponent(name)
    }

    @discardableResult
    func saveSync(_ draft: MailLocalDraft) -> Bool {
        lock.withLock {
            try? FileManager.default.createDirectory(at: draftsDir, withIntermediateDirectories: true)
            guard let data = try? encoder.encode(draft) else { return false }
            do {
                try data.write(to: fileURL(for: draft.draftKey), options: .atomic)
                return true
            } catch {
                return false
            }
        }
    }

    func loadSync(key: String) -> MailLocalDraft? {
        lock.withLock {
            guard let data = try? Data(contentsOf: fileURL(for: key)) else { return nil }
            return try? decoder.decode(MailLocalDraft.self, from: data)
        }
    }

    func listSync() -> [MailLocalDraft] {
        lock.withLock {
            guard let files = try? FileManager.default.contentsOfDirectory(
                at: draftsDir,
                includingPropertiesForKeys: nil,
                options: .skipsHiddenFiles
            ) else { return [] }
            var out: [MailLocalDraft] = []
            for f in files where f.pathExtension == "json" {
                if let data = try? Data(contentsOf: f),
                   let draft = try? decoder.decode(MailLocalDraft.self, from: data) {
                    out.append(draft)
                }
            }
            return out.sorted { $0.updatedAt > $1.updatedAt }
        }
    }

    func removeSync(key: String) {
        lock.withLock {
            try? FileManager.default.removeItem(at: fileURL(for: key))
        }
    }

    func clearAllSync() {
        lock.withLock {
            try? FileManager.default.removeItem(at: draftsDir)
            try? FileManager.default.createDirectory(at: draftsDir, withIntermediateDirectories: true)
        }
    }
}

/// 附件临时预览目录管理（同一附件复用缓存，退出或清缓存时自动回收 `/tmp` 垃圾）
enum MailPreviewFileManager {
    static var directory: URL {
        let dir = FileManager.default.temporaryDirectory.appendingPathComponent("hkmail-previews", isDirectory: true)
        try? FileManager.default.createDirectory(at: dir, withIntermediateDirectories: true)
        return dir
    }

    static func cachedFileURL(cacheKey: String, filename: String) -> URL {
        let digest = SHA256.hash(data: Data(cacheKey.utf8))
        let prefix = digest.prefix(8).map { String(format: "%02x", $0) }.joined()
        let safeName = filename
            .replacingOccurrences(of: "/", with: "_")
            .replacingOccurrences(of: ":", with: "_")
            .trimmingCharacters(in: .whitespacesAndNewlines)
        let finalName = safeName.isEmpty ? "attachment" : safeName
        let subDir = directory.appendingPathComponent(prefix, isDirectory: true)
        try? FileManager.default.createDirectory(at: subDir, withIntermediateDirectories: true)
        return subDir.appendingPathComponent(finalName)
    }

    static func cleanupAll() {
        let dir = FileManager.default.temporaryDirectory.appendingPathComponent("hkmail-previews", isDirectory: true)
        try? FileManager.default.removeItem(at: dir)
    }
}

/// 本地原生离线缓存：原子落盘保存视图快照、已读会话全文、发件箱、本地草稿与旗标，支持冷启动秒开与断网离线阅读/搜索。
actor MailOfflineCache {
    private let baseDir: URL
    private let listsDir: URL
    private let detailsDir: URL
    let draftStorage: MailLocalDraftStorage
    private let maxDetailEntries = 140
    private let encoder = JSONEncoder()
    private let decoder = JSONDecoder()

    init(rootURL: URL? = nil) {
        let root: URL
        if let rootURL {
            root = rootURL
        } else {
            let appSupport = FileManager.default.urls(for: .applicationSupportDirectory, in: .userDomainMask).first
                ?? FileManager.default.temporaryDirectory
            root = appSupport.appendingPathComponent("org.hakoniwa.mail/Cache", isDirectory: true)
        }
        self.baseDir = root
        self.listsDir = root.appendingPathComponent("lists", isDirectory: true)
        self.detailsDir = root.appendingPathComponent("details", isDirectory: true)
        self.draftStorage = MailLocalDraftStorage(rootURL: root)
        try? FileManager.default.createDirectory(at: listsDir, withIntermediateDirectories: true)
        try? FileManager.default.createDirectory(at: detailsDir, withIntermediateDirectories: true)
    }

    private func hashedFilename(_ rawKey: String) -> String {
        let digest = SHA256.hash(data: Data(rawKey.utf8))
        return digest.map { String(format: "%02x", $0) }.joined() + ".json"
    }

    // MARK: - Thread List Snapshots

    func saveThreads(_ response: MailThreadsResponse, tab: MailTab, account: String, grouped: Bool, domain: String) {
        let key = "\(account.lowercased())|\(tab.rawValue)|\(grouped ? "g" : "f")|\(domain.lowercased())"
        let file = listsDir.appendingPathComponent(hashedFilename(key))
        guard let data = try? encoder.encode(response) else { return }
        try? data.write(to: file, options: .atomic)
    }

    func loadThreads(tab: MailTab, account: String, grouped: Bool, domain: String) -> MailThreadsResponse? {
        let key = "\(account.lowercased())|\(tab.rawValue)|\(grouped ? "g" : "f")|\(domain.lowercased())"
        let file = listsDir.appendingPathComponent(hashedFilename(key))
        guard let data = try? Data(contentsOf: file) else { return nil }
        return try? decoder.decode(MailThreadsResponse.self, from: data)
    }

    // MARK: - Thread Details (LRU Offline Reading)

    func saveDetail(_ detail: MailThreadDetail) {
        let key = "\(detail.thread.account.lowercased())::\(detail.thread.threadKey)"
        let file = detailsDir.appendingPathComponent(hashedFilename(key))
        guard let data = try? encoder.encode(detail) else { return }
        try? data.write(to: file, options: .atomic)
        pruneDetailsIfNeeded()
    }

    func loadDetail(account: String, threadKey: String) -> MailThreadDetail? {
        let key = "\(account.lowercased())::\(threadKey)"
        let file = detailsDir.appendingPathComponent(hashedFilename(key))
        guard let data = try? Data(contentsOf: file) else { return nil }
        // 刷新修改时间用于 LRU
        try? FileManager.default.setAttributes([.modificationDate: Date()], ofItemAtPath: file.path)
        return try? decoder.decode(MailThreadDetail.self, from: data)
    }

    // MARK: - Offline Search Across Cached Snapshots

    func searchCachedThreads(
        query: String,
        tab: MailTab,
        account: String,
        unreadOnly: Bool,
        hasAttachmentOnly: Bool,
        domain: String
    ) -> [MailThreadSummary] {
        let fm = FileManager.default
        guard let files = try? fm.contentsOfDirectory(
            at: listsDir,
            includingPropertiesForKeys: nil,
            options: .skipsHiddenFiles
        ) else { return [] }

        var byID: [String: MailThreadSummary] = [:]
        // 优先加载当前视图快照
        if let direct = loadThreads(tab: tab, account: account, grouped: false, domain: domain) {
            for t in direct.threads { byID[t.id] = t }
        }
        // 跨缓存合并更多本地快照（搜索时可覆盖已缓存的全量视图）
        for f in files where f.pathExtension == "json" {
            guard let data = try? Data(contentsOf: f),
                  let snap = try? decoder.decode(MailThreadsResponse.self, from: data) else { continue }
            for t in snap.threads where byID[t.id] == nil {
                byID[t.id] = t
            }
        }

        let needle = query.trimmingCharacters(in: .whitespacesAndNewlines).lowercased()
        let terms = needle.split(separator: " ").map(String.init)
        let acctLower = account.lowercased()
        let domLower = domain.lowercased()

        let filtered = byID.values.filter { t in
            if acctLower != "all" && !acctLower.isEmpty && t.account.lowercased() != acctLower {
                return false
            }
            if !domLower.isEmpty && t.senderDomain.lowercased() != domLower {
                return false
            }
            if unreadOnly && !t.isUnread {
                return false
            }
            if hasAttachmentOnly && !t.hasAttachments {
                return false
            }
            if needle.isEmpty {
                switch tab {
                case .unread: return t.isUnread && t.box == "inbox"
                case .trash: return t.isTrashed
                case .sent: return t.box == "sent"
                case .spam: return t.box == "spam"
                case .snoozed: return t.isSnoozed
                case .waiting: return t.waitingReplySince != nil
                case .archivedNoise: return t.lane == "archive" && !t.isTrashed && t.box != "spam"
                default: return !t.isTrashed && t.box != "spam"
                }
            }
            let hay = [t.from, t.fromName, t.fromAddr, t.subject, t.snippet, t.summary, t.action, t.platformName]
                .joined(separator: " ")
                .lowercased()
            return terms.allSatisfy { hay.contains($0) }
        }
        return filtered.sorted { ($0.parsedDate ?? .distantPast) > ($1.parsedDate ?? .distantPast) }
    }

    // MARK: - Outbox Snapshot

    func saveOutbox(_ outbox: MailOutboxResponse) {
        let file = baseDir.appendingPathComponent("outbox.json")
        guard let data = try? encoder.encode(outbox) else { return }
        try? data.write(to: file, options: .atomic)
    }

    func loadOutbox() -> MailOutboxResponse? {
        let file = baseDir.appendingPathComponent("outbox.json")
        guard let data = try? Data(contentsOf: file) else { return nil }
        return try? decoder.decode(MailOutboxResponse.self, from: data)
    }

    // MARK: - Flagged Threads (Persistent Local Flags)

    func saveFlaggedThreads(_ threads: [String: MailThreadSummary]) {
        let file = baseDir.appendingPathComponent("flagged.json")
        guard let data = try? encoder.encode(threads) else { return }
        try? data.write(to: file, options: .atomic)
    }

    func loadFlaggedThreads() -> [String: MailThreadSummary] {
        let file = baseDir.appendingPathComponent("flagged.json")
        guard let data = try? Data(contentsOf: file),
              let decoded = try? decoder.decode([String: MailThreadSummary].self, from: data) else {
            return [:]
        }
        return decoded
    }

    // MARK: - Local Drafts

    func saveLocalDraft(_ draft: MailLocalDraft) {
        draftStorage.saveSync(draft)
    }

    func listLocalDrafts() -> [MailLocalDraft] {
        draftStorage.listSync()
    }

    func removeLocalDraft(key: String) {
        draftStorage.removeSync(key: key)
    }

    func clearAll(includeLocalDrafts: Bool = false) {
        try? FileManager.default.removeItem(at: listsDir)
        try? FileManager.default.removeItem(at: detailsDir)
        try? FileManager.default.removeItem(at: baseDir.appendingPathComponent("outbox.json"))
        if includeLocalDrafts {
            draftStorage.clearAllSync()
            try? FileManager.default.removeItem(at: baseDir.appendingPathComponent("flagged.json"))
        }
        MailPreviewFileManager.cleanupAll()
        try? FileManager.default.createDirectory(at: listsDir, withIntermediateDirectories: true)
        try? FileManager.default.createDirectory(at: detailsDir, withIntermediateDirectories: true)
    }

    private func pruneDetailsIfNeeded() {
        let fm = FileManager.default
        guard let files = try? fm.contentsOfDirectory(
            at: detailsDir,
            includingPropertiesForKeys: [.contentModificationDateKey],
            options: .skipsHiddenFiles
        ), files.count > maxDetailEntries else {
            return
        }
        let sorted = files.sorted { lhs, rhs in
            let d1 = (try? lhs.resourceValues(forKeys: [.contentModificationDateKey]).contentModificationDate) ?? .distantPast
            let d2 = (try? rhs.resourceValues(forKeys: [.contentModificationDateKey]).contentModificationDate) ?? .distantPast
            return d1 < d2
        }
        for stale in sorted.prefix(files.count - maxDetailEntries) {
            try? fm.removeItem(at: stale)
        }
    }
}
