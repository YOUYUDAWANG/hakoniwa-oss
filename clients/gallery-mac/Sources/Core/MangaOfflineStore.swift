import Foundation
import ImageIO

/// 单话离线条目元数据（磁盘存为 manifest.json）。
/// 不变量：磁盘上 page_00000.img ..< page_<saved>.img 始终为已校验落盘的连续前缀。
struct MangaOfflineEntry: Codable, Equatable, Sendable {
    var key: String
    var book: MangaBookSummary
    var chapter: MangaChapter
    var count: Int
    var saved: Int
    var sizeBytes: Int64
    var updatedAt: Int64

    var isComplete: Bool { count > 0 && saved >= count }
    var hasLocalPages: Bool { saved > 0 }

    var formattedSize: String {
        let mb = Double(sizeBytes) / 1_048_576.0
        if mb >= 0.1 {
            return String(format: "%.1f MB", mb)
        }
        let kb = max(1, Int(round(Double(sizeBytes) / 1024.0)))
        return "\(kb) KB"
    }

    static func makeKey(bookID: Int, chapterID: Int) -> String {
        "\(bookID)/\(chapterID)"
    }
}

enum MangaOfflineStoreError: Error, Equatable {
    case nonContiguousPage(expected: Int, got: Int)
    case entryNotFound(String)
    case pageOutOfBounds(page: Int, count: Int)
    case invalidImageData
}

/// 原生漫画离线磁盘存储：
/// - 根目录默认位于 Application Support/org.hakoniwa.gallery/MangaOffline
/// - 按 `<bookID>_<chapterID>/` 独立分目录存放 `manifest.json` 与 `page_00000.img`
/// - 页文件先原子落盘，再原子推进 manifest.saved，重启自检保证「停止即连续前缀」
/// - 不读取旧壳 WKWebView IndexedDB（hk.manga.offline）
final class MangaOfflineStore: @unchecked Sendable {
    static let defaultRootDirectory: URL = {
        let base = FileManager.default.urls(for: .applicationSupportDirectory, in: .userDomainMask).first
            ?? URL(fileURLWithPath: NSTemporaryDirectory(), isDirectory: true)
        return base
            .appendingPathComponent("org.hakoniwa.gallery", isDirectory: true)
            .appendingPathComponent("MangaOffline", isDirectory: true)
    }()

    let rootDirectory: URL
    private let entriesDirectory: URL
    private let fileManager: FileManager
    private let lock = NSLock()
    private var entriesByKey: [String: MangaOfflineEntry] = [:]

    init(rootDirectory: URL = MangaOfflineStore.defaultRootDirectory, fileManager: FileManager = .default) {
        self.rootDirectory = rootDirectory
        self.entriesDirectory = rootDirectory.appendingPathComponent("entries", isDirectory: true)
        self.fileManager = fileManager
        try? fileManager.createDirectory(at: entriesDirectory, withIntermediateDirectories: true)
        reloadFromDisk()
    }

    // MARK: - 路径辅助

    func entryDirectory(forKey key: String) -> URL {
        let safe = key.replacingOccurrences(of: "/", with: "_")
        return entriesDirectory.appendingPathComponent(safe, isDirectory: true)
    }

    func manifestURL(forKey key: String) -> URL {
        entryDirectory(forKey: key).appendingPathComponent("manifest.json")
    }

    func rawPageURL(forKey key: String, page: Int) -> URL {
        entryDirectory(forKey: key).appendingPathComponent(String(format: "page_%05d.img", page))
    }

    // MARK: - 查询

    func entry(forKey key: String) -> MangaOfflineEntry? {
        lock.withLock { entriesByKey[key] }
    }

    func entry(bookID: Int, chapterID: Int) -> MangaOfflineEntry? {
        entry(forKey: MangaOfflineEntry.makeKey(bookID: bookID, chapterID: chapterID))
    }

    func allEntries() -> [MangaOfflineEntry] {
        lock.withLock {
            entriesByKey.values.sorted { lhs, rhs in
                if lhs.updatedAt != rhs.updatedAt { return lhs.updatedAt > rhs.updatedAt }
                return lhs.key < rhs.key
            }
        }
    }

    func entries(forBookID bookID: Int) -> [MangaOfflineEntry] {
        lock.withLock {
            entriesByKey.values
                .filter { $0.book.id == bookID }
                .sorted { $0.chapter.id < $1.chapter.id }
        }
    }

    func completedEntries(forBookID bookID: Int) -> [MangaOfflineEntry] {
        entries(forBookID: bookID).filter(\.isComplete)
    }

    /// 返回已落盘连续前缀内的本地文件 URL；越界或不存在则返回 nil。
    func pageFileURL(forKey key: String, page: Int) -> URL? {
        guard page >= 0 else { return nil }
        let saved = lock.withLock { entriesByKey[key]?.saved ?? 0 }
        guard page < saved else { return nil }
        let url = rawPageURL(forKey: key, page: page)
        return fileManager.fileExists(atPath: url.path) ? url : nil
    }

    /// 返回指定书籍当前已离线下载（含部分连续前缀）的统计摘要
    func bookDownloadSummary(bookID: Int) -> (completedChapters: Int, partialChapters: Int, totalPages: Int, totalBytes: Int64) {
        let list = entries(forBookID: bookID)
        var completed = 0
        var partial = 0
        var pages = 0
        var bytes: Int64 = 0
        for e in list {
            if e.isComplete { completed += 1 }
            else if e.saved > 0 { partial += 1 }
            pages += e.saved
            bytes += e.sizeBytes
        }
        return (completed, partial, pages, bytes)
    }

    // MARK: - 启动自检与连续前缀恢复

    /// 重新扫描磁盘并校验连续前缀：
    /// 1) 清理 index >= manifest.saved 的孤儿页文件（例如写完页图后进程强退、manifest 尚未推进）
    /// 2) 若 0..<manifest.saved 出现缺失页，向前回退 saved 至最后一个连续有效前缀并重写 manifest
    func reloadFromDisk() {
        try? fileManager.createDirectory(at: entriesDirectory, withIntermediateDirectories: true)
        guard let dirs = try? fileManager.contentsOfDirectory(
            at: entriesDirectory,
            includingPropertiesForKeys: [.isDirectoryKey],
            options: [.skipsHiddenFiles]
        ) else {
            lock.withLock { entriesByKey = [:] }
            return
        }

        var loaded: [String: MangaOfflineEntry] = [:]
        let decoder = JSONDecoder()

        for dir in dirs {
            let mURL = dir.appendingPathComponent("manifest.json")
            guard let raw = try? Data(contentsOf: mURL),
                  var entry = try? decoder.decode(MangaOfflineEntry.self, from: raw),
                  entry.count > 0 else {
                // 启动自检清理已损坏且无法解析的孤儿目录，避免永久占据磁盘。
                try? fileManager.removeItem(at: dir)
                continue
            }

            let targetSaved = min(max(0, entry.saved), entry.count)
            var verifiedSaved = 0
            var verifiedBytes: Int64 = 0
            for idx in 0..<targetSaved {
                let pURL = dir.appendingPathComponent(String(format: "page_%05d.img", idx))
                if let attrs = try? fileManager.attributesOfItem(atPath: pURL.path),
                   let size = (attrs[.size] as? NSNumber)?.int64Value,
                   size > 0 {
                    verifiedSaved = idx + 1
                    verifiedBytes += size
                } else {
                    break
                }
            }

            // 清理超出连续前缀的孤儿页文件
            if let files = try? fileManager.contentsOfDirectory(at: dir, includingPropertiesForKeys: nil) {
                for f in files {
                    let name = f.lastPathComponent
                    guard name.hasPrefix("page_"), name.hasSuffix(".img") else { continue }
                    let numStr = name.dropFirst("page_".count).dropLast(".img".count)
                    if let idx = Int(numStr), idx >= verifiedSaved {
                        try? fileManager.removeItem(at: f)
                    }
                }
            }

            let needsRewrite = (verifiedSaved != entry.saved) || (verifiedBytes != entry.sizeBytes)
            entry.saved = verifiedSaved
            entry.sizeBytes = verifiedBytes
            if needsRewrite {
                try? writeManifestAtomically(entry, to: mURL)
            }
            loaded[entry.key] = entry
        }

        lock.withLock { entriesByKey = loaded }
    }

    // MARK: - 写入与删除

    /// 初始化或恢复章节离线条目；若总页数未变，保留已有连续前缀。
    @discardableResult
    func prepareEntry(book: MangaBookSummary, chapter: MangaChapter, count: Int) throws -> MangaOfflineEntry {
        guard count > 0 else {
            throw MangaOfflineStoreError.pageOutOfBounds(page: 0, count: count)
        }
        let key = MangaOfflineEntry.makeKey(bookID: book.id, chapterID: chapter.id)
        let dir = entryDirectory(forKey: key)
        try fileManager.createDirectory(at: dir, withIntermediateDirectories: true)

        return try lock.withLock {
            let now = Int64(Date().timeIntervalSince1970 * 1000)
            if var existing = entriesByKey[key], existing.count == count {
                existing.book = book
                existing.chapter = chapter
                existing.updatedAt = now
                try writeManifestAtomically(existing, to: manifestURL(forKey: key))
                entriesByKey[key] = existing
                return existing
            }

            // 首次创建或总页数变更：清理旧页文件，从 0 重建连续前缀
            if let oldFiles = try? fileManager.contentsOfDirectory(at: dir, includingPropertiesForKeys: nil) {
                for f in oldFiles where f.lastPathComponent.hasPrefix("page_") {
                    try? fileManager.removeItem(at: f)
                }
            }
            let fresh = MangaOfflineEntry(
                key: key,
                book: book,
                chapter: chapter,
                count: count,
                saved: 0,
                sizeBytes: 0,
                updatedAt: now
            )
            try writeManifestAtomically(fresh, to: manifestURL(forKey: key))
            entriesByKey[key] = fresh
            return fresh
        }
    }

    /// 校验二进制数据是否为可解码图片（对应旧版 offline.js 的 img.decode()）
    static func isValidImageData(_ data: Data) -> Bool {
        guard !data.isEmpty,
              let src = CGImageSourceCreateWithData(data as CFData, nil),
              CGImageSourceGetCount(src) > 0 else {
            return false
        }
        if let props = CGImageSourceCopyPropertiesAtIndex(src, 0, nil) as? [CFString: Any],
           let w = props[kCGImagePropertyPixelWidth] as? Int,
           let h = props[kCGImagePropertyPixelHeight] as? Int {
            return w > 0 && h > 0
        }
        return CGImageSourceCreateImageAtIndex(src, 0, nil) != nil
    }

    /// 追加下一连续页：先原子写页文件，再原子推进 manifest.saved。
    @discardableResult
    func appendNextPage(
        key: String,
        pageIndex: Int,
        data: Data,
        validateImage: Bool = true
    ) throws -> MangaOfflineEntry {
        if validateImage, !Self.isValidImageData(data) {
            throw MangaOfflineStoreError.invalidImageData
        }

        return try lock.withLock {
            guard var entry = entriesByKey[key] else {
                throw MangaOfflineStoreError.entryNotFound(key)
            }
            guard pageIndex < entry.count else {
                throw MangaOfflineStoreError.pageOutOfBounds(page: pageIndex, count: entry.count)
            }
            guard pageIndex == entry.saved else {
                throw MangaOfflineStoreError.nonContiguousPage(expected: entry.saved, got: pageIndex)
            }

            let dir = entryDirectory(forKey: key)
            try fileManager.createDirectory(at: dir, withIntermediateDirectories: true)
            let pURL = rawPageURL(forKey: key, page: pageIndex)
            try data.write(to: pURL, options: .atomic)

            entry.saved = pageIndex + 1
            entry.sizeBytes += Int64(data.count)
            entry.updatedAt = Int64(Date().timeIntervalSince1970 * 1000)
            try writeManifestAtomically(entry, to: manifestURL(forKey: key))
            entriesByKey[key] = entry
            return entry
        }
    }

    /// 删除整话离线数据与 manifest
    func delete(key: String) throws {
        let dir = entryDirectory(forKey: key)
        lock.withLock {
            _ = entriesByKey.removeValue(forKey: key)
        }
        if fileManager.fileExists(atPath: dir.path) {
            try fileManager.removeItem(at: dir)
        }
    }

    private func writeManifestAtomically(_ entry: MangaOfflineEntry, to url: URL) throws {
        let encoder = JSONEncoder()
        encoder.outputFormatting = [.sortedKeys]
        let data = try encoder.encode(entry)
        try data.write(to: url, options: .atomic)
    }
}

/// 离线下载调度器：支持下载、暂停、断点续传（沿用连续前缀）与删除，遇 401 立刻中止。
@MainActor
final class MangaDownloadManager {
    let store: MangaOfflineStore
    let api: any MangaAPIProviding

    private(set) var activeKey: String?
    private(set) var queuedKeys: [String] = []
    private var queuedJobs: [(book: MangaBookSummary, chapter: MangaChapter)] = []
    private(set) var lastNotice: String?
    private(set) var lastError: String?
    private var activeTask: Task<Void, Never>?

    var onChange: (() -> Void)?
    var onAuthRequired: (() -> Void)?

    init(store: MangaOfflineStore, api: any MangaAPIProviding) {
        self.store = store
        self.api = api
    }

    func isDownloading(key: String) -> Bool {
        activeKey == key && activeTask != nil
    }

    func isQueued(key: String) -> Bool {
        queuedKeys.contains(key)
    }

    func toggleDownload(book: MangaBookSummary, chapter: MangaChapter) {
        let key = MangaOfflineEntry.makeKey(bookID: book.id, chapterID: chapter.id)
        if isDownloading(key: key) {
            pause(key: key)
            return
        }
        if isQueued(key: key) {
            removeFromQueue(key: key)
            return
        }
        startOrResume(book: book, chapter: chapter)
    }

    private func removeFromQueue(key: String) {
        guard let idx = queuedKeys.firstIndex(of: key) else { return }
        queuedKeys.remove(at: idx)
        if idx < queuedJobs.count { queuedJobs.remove(at: idx) }
        lastNotice = "已移出下载队列"
        onChange?()
    }

    @discardableResult
    func startOrResume(book: MangaBookSummary, chapter: MangaChapter) -> Task<Void, Never> {
        let key = MangaOfflineEntry.makeKey(bookID: book.id, chapterID: chapter.id)
        if let existing = activeTask, activeKey == key {
            return existing
        }
        if let otherKey = activeKey, otherKey != key {
            // 多话排队下载：不粗暴掐断当前在下的章节，按顺序排队接续。
            if !queuedKeys.contains(key) {
                queuedKeys.append(key)
                queuedJobs.append((book, chapter))
                lastNotice = "已将「\(chapter.title)」加入下载队列"
                onChange?()
            }
            return activeTask ?? Task {}
        }

        lastError = nil
        lastNotice = nil
        activeKey = key
        onChange?()

        let task = Task { @MainActor [weak self] in
            guard let self else { return }
            defer {
                if self.activeKey == key {
                    self.activeKey = nil
                    self.activeTask = nil
                }
                self.onChange?()
                self.pumpNextQueuedDownload()
            }

            do {
                var entry: MangaOfflineEntry
                if let existing = self.store.entry(forKey: key), existing.count > 0 {
                    entry = existing
                } else {
                    let count = try await self.api.fetchPageCount(bookID: book.id, chapterID: chapter.id)
                    try Task.checkCancellation()
                    entry = try self.store.prepareEntry(book: book, chapter: chapter, count: count)
                    self.onChange?()
                }

                while entry.saved < entry.count {
                    try Task.checkCancellation()
                    let pageIndex = entry.saved
                    var pageData: Data?
                    var lastErr: Error?
                    for attempt in 0..<3 {
                        do {
                            pageData = try await self.api.fetchPageData(bookID: book.id, chapterID: chapter.id, page: pageIndex)
                            break
                        } catch let apiErr as GalleryError where apiErr.status == 401 || apiErr.status == 403 {
                            throw apiErr
                        } catch {
                            lastErr = error
                            if attempt < 2 {
                                try? await Task.sleep(for: .milliseconds(500 * (attempt + 1)))
                                try Task.checkCancellation()
                            }
                        }
                    }
                    guard let data = pageData else {
                        throw lastErr ?? GalleryError(message: "单页拉取失败", status: 0)
                    }
                    try Task.checkCancellation()
                    let offlineStore = self.store
                    entry = try await Task.detached(priority: .utility) {
                        try offlineStore.appendNextPage(key: key, pageIndex: pageIndex, data: data)
                    }.value
                    self.onChange?()
                }

                self.lastNotice = "\(chapter.title) 已下载完成"
            } catch is CancellationError {
                self.lastNotice = "已暂停下载，已保存的连续页面保留在本机"
            } catch let urlErr as URLError where urlErr.code == .cancelled {
                self.lastNotice = "已暂停下载，已保存的连续页面保留在本机"
            } catch let apiErr as GalleryError {
                self.lastError = apiErr.message
                if apiErr.status == 401 || apiErr.status == 403 {
                    self.queuedKeys.removeAll()
                    self.queuedJobs.removeAll()
                    self.onAuthRequired?()
                }
            } catch {
                self.lastError = "下载中断 · 可随时继续"
            }
        }
        activeTask = task
        return task
    }

    private func pumpNextQueuedDownload() {
        guard activeKey == nil, !queuedJobs.isEmpty else { return }
        let next = queuedJobs.removeFirst()
        queuedKeys.removeFirst()
        _ = startOrResume(book: next.book, chapter: next.chapter)
    }

    func pause(key: String) {
        if let idx = queuedKeys.firstIndex(of: key) {
            queuedKeys.remove(at: idx)
            if idx < queuedJobs.count { queuedJobs.remove(at: idx) }
            onChange?()
            return
        }
        guard activeKey == key else { return }
        activeTask?.cancel()
        activeTask = nil
        activeKey = nil
        onChange?()
    }

    func pauseAll() {
        queuedKeys.removeAll()
        queuedJobs.removeAll()
        activeTask?.cancel()
        activeTask = nil
        activeKey = nil
        onChange?()
    }

    func delete(key: String) throws {
        if isQueued(key: key) {
            removeFromQueue(key: key)
        }
        if activeKey == key {
            pause(key: key)
        }
        try store.delete(key: key)
        lastNotice = "已删除本机离线章节"
        onChange?()
    }
}
