import Foundation

/// 漫画书架、阅读进度记忆与离线待同步队列管理器。
/// - 本地持久化：`library.json`（书架快照与进度）+ `pending_ops.json`（离线待同步写队列）
/// - 服务端同步：沿用 GET /api/books/manga/shelf 与 POST /api/books/manga/shelf/{id}
/// - 合并语义：按 progress.at 时间戳保留最新进度，不因离线或跨设备覆盖用户较新阅读位置
@MainActor
final class MangaLibraryStore {
    nonisolated static let defaultDirectory: URL = {
        let base = FileManager.default.urls(for: .applicationSupportDirectory, in: .userDomainMask).first
            ?? URL(fileURLWithPath: NSTemporaryDirectory(), isDirectory: true)
        return base
            .appendingPathComponent("org.hakoniwa.gallery", isDirectory: true)
            .appendingPathComponent("MangaLibrary", isDirectory: true)
    }()

    struct ResolvedChapterPages: Equatable, Sendable {
        var pageURLs: [String]
        var totalCount: Int
        var offlinePrefixCount: Int
        var isFullyOffline: Bool
        var isOfflineOnly: Bool
    }

    let storageDirectory: URL
    let api: any MangaAPIProviding
    let offlineStore: MangaOfflineStore
    private let fileManager: FileManager

    private var booksByID: [Int: MangaBook] = [:]
    private var pendingOps: [String: MangaPendingOp] = [:]
    private var revision: Int = 0
    private var isFlushing = false

    private(set) var lastSyncError: GalleryError?
    private(set) var isUsingLocalFallback = false

    var onChange: (() -> Void)?

    private var libraryFileURL: URL { storageDirectory.appendingPathComponent("library.json") }
    private var pendingOpsFileURL: URL { storageDirectory.appendingPathComponent("pending_ops.json") }

    init(
        api: any MangaAPIProviding,
        offlineStore: MangaOfflineStore,
        storageDirectory: URL = MangaLibraryStore.defaultDirectory,
        fileManager: FileManager = .default
    ) {
        self.api = api
        self.offlineStore = offlineStore
        self.storageDirectory = storageDirectory
        self.fileManager = fileManager
        try? fileManager.createDirectory(at: storageDirectory, withIntermediateDirectories: true)
        loadLocalState()
    }

    // MARK: - 读取视图数据

    func book(id: Int) -> MangaBook? {
        if let existing = booksByID[id] {
            return existing
        }
        // 离线已下载过但尚未出现在书架快照里的作品也可见
        if let offline = offlineStore.entries(forBookID: id).first {
            return MangaBook(id: offline.book.id, title: offline.book.title, lang: offline.book.lang)
        }
        return nil
    }

    /// 全部已知作品（合并服务端书架、本机记录与本机已下载漫画）
    func allBooks() -> [MangaBook] {
        var merged = booksByID
        for entry in offlineStore.allEntries() where merged[entry.book.id] == nil {
            merged[entry.book.id] = MangaBook(
                id: entry.book.id,
                title: entry.book.title,
                lang: entry.book.lang
            )
        }
        return merged.values.sorted { lhs, rhs in
            let lt = lhs.progress?.at ?? lhs.addedAt ?? 0
            let rt = rhs.progress?.at ?? rhs.addedAt ?? 0
            if lt != rt { return lt > rt }
            return lhs.id > rhs.id
        }
    }

    func recentBooks() -> [MangaBook] {
        allBooks()
            .filter { $0.progress != nil }
            .sorted { ($0.progress?.at ?? 0) > ($1.progress?.at ?? 0) }
    }

    func pinnedBooks() -> [MangaBook] {
        allBooks().filter(\.pinned)
    }

    func offlineBooks() -> [MangaBook] {
        let offlineIDs = Set(offlineStore.allEntries().filter(\.hasLocalPages).map(\.book.id))
        return allBooks().filter { offlineIDs.contains($0.id) }
    }

    func pendingOperationCount() -> Int {
        pendingOps.count
    }

    func pendingOperations() -> [MangaPendingOp] {
        pendingOps.values.sorted { $0.queueKey < $1.queueKey }
    }

    // MARK: - 同步与合并

    /// 先冲刷本地待同步写队列，再拉取远端书架并按时间戳合并；
    /// 若认证失败（401/403）或断网，不丢弃本地书架与待同步队列，并向调用方抛出错误。
    @discardableResult
    func syncShelf() async throws -> [MangaBook] {
        do {
            try await flushPendingOperations()
            let startRev = revision
            let remoteItems = try await api.fetchShelf()
            guard startRev == revision else {
                lastSyncError = nil
                isUsingLocalFallback = false
                return allBooks()
            }

            for var remote in remoteItems {
                if let local = booksByID[remote.id] {
                    if (local.progress?.at ?? 0) > (remote.progress?.at ?? 0) {
                        remote.progress = local.progress
                        for (cid, pair) in local.positions {
                            remote.positions[cid] = pair
                        }
                    }
                    // 尚未同步出去的本机操作继续覆盖
                    for op in pendingOps.values where op.bookID == remote.id {
                        switch op.action {
                        case .pin:
                            if let enabled = op.enabled { remote.pinned = enabled }
                        case .mark:
                            if let pos = op.position {
                                let key = "\(pos.chapter.id)-\(pos.page)"
                                if op.enabled == true {
                                    remote.marks[key] = pos
                                } else {
                                    remote.marks.removeValue(forKey: key)
                                }
                            }
                        case .read:
                            if let pos = op.position, pos.at >= (remote.progress?.at ?? 0) {
                                remote.progress = pos
                                remote.setChapterPosition(pos.chapter.id, page: pos.page, count: pos.count)
                            }
                        }
                    }
                }
                booksByID[remote.id] = remote
            }

            persistLocalState()
            lastSyncError = nil
            isUsingLocalFallback = false
            onChange?()
            return allBooks()
        } catch let err as GalleryError {
            lastSyncError = err
            isUsingLocalFallback = true
            onChange?()
            throw err
        } catch {
            let wrapped = GalleryError(message: "同步书架失败，当前显示本机记录", status: 0)
            lastSyncError = wrapped
            isUsingLocalFallback = true
            onChange?()
            throw wrapped
        }
    }

    func flushPendingOperations() async throws {
        guard !isFlushing, !pendingOps.isEmpty else { return }
        isFlushing = true
        defer { isFlushing = false }

        let keys = pendingOps.keys.sorted()
        for key in keys {
            guard let op = pendingOps[key] else { continue }
            do {
                try await api.saveOperation(op)
                if pendingOps[key] == op {
                    pendingOps.removeValue(forKey: key)
                    persistLocalState()
                }
            } catch let err as GalleryError where (400..<500).contains(err.status) && ![401, 403, 408, 429].contains(err.status) {
                // 永久性 4xx 毒丸操作移出队列，防止永远阻塞后续进度与收藏同步。
                if pendingOps[key] == op {
                    pendingOps.removeValue(forKey: key)
                    persistLocalState()
                }
            }
        }
    }

    // MARK: - 本地变更（立即持久化 + 异步同步服务端）

    @discardableResult
    func recordReadProgress(
        book inputBook: MangaBook,
        chapter: MangaChapter,
        page: Int,
        count: Int,
        at timestampMs: Int64 = Int64(Date().timeIntervalSince1970 * 1000),
        syncImmediately: Bool = true
    ) -> MangaBook {
        guard count > 0, page >= 0, page < count else {
            return booksByID[inputBook.id] ?? inputBook
        }
        var book = booksByID[inputBook.id] ?? inputBook
        let pos = MangaPosition(chapter: chapter.ref, page: page, count: count, at: timestampMs)
        book.progress = pos
        book.setChapterPosition(chapter.id, page: page, count: count)
        booksByID[book.id] = book

        let op = MangaPendingOp.read(book: book.summary, position: pos)
        pendingOps[op.queueKey] = op
        revision += 1
        persistLocalState()
        onChange?()

        if syncImmediately {
            Task { @MainActor [weak self] in
                try? await self?.flushPendingOperations()
            }
        }
        return book
    }

    @discardableResult
    func togglePin(book inputBook: MangaBook, syncImmediately: Bool = true) -> MangaBook {
        var book = booksByID[inputBook.id] ?? inputBook
        book.pinned.toggle()
        if book.pinned && book.addedAt == nil {
            book.addedAt = Int64(Date().timeIntervalSince1970 * 1000)
        }
        booksByID[book.id] = book

        let op = MangaPendingOp.pin(book: book.summary, enabled: book.pinned)
        pendingOps[op.queueKey] = op
        revision += 1
        persistLocalState()
        onChange?()

        if syncImmediately {
            Task { @MainActor [weak self] in
                try? await self?.flushPendingOperations()
            }
        }
        return book
    }

    @discardableResult
    func toggleMark(
        book inputBook: MangaBook,
        chapter: MangaChapter,
        page: Int,
        count: Int,
        at timestampMs: Int64 = Int64(Date().timeIntervalSince1970 * 1000),
        syncImmediately: Bool = true
    ) -> (book: MangaBook, enabled: Bool) {
        guard count > 0, page >= 0, page < count else {
            return (booksByID[inputBook.id] ?? inputBook, false)
        }
        var book = booksByID[inputBook.id] ?? inputBook
        let key = "\(chapter.id)-\(page)"
        let pos = MangaPosition(chapter: chapter.ref, page: page, count: count, at: timestampMs)
        let enabled = book.marks[key] == nil
        if enabled {
            book.marks[key] = pos
        } else {
            book.marks.removeValue(forKey: key)
        }
        booksByID[book.id] = book

        let op = MangaPendingOp.mark(book: book.summary, position: pos, enabled: enabled)
        pendingOps[op.queueKey] = op
        revision += 1
        persistLocalState()
        onChange?()

        if syncImmediately {
            Task { @MainActor [weak self] in
                try? await self?.flushPendingOperations()
            }
        }
        return (book, enabled)
    }

    func resumePage(for book: MangaBook, chapterID: Int) -> Int {
        let current = booksByID[book.id] ?? book
        if let p = current.progress, p.chapter.id == chapterID {
            return max(0, p.page)
        }
        if let pair = current.chapterPosition(chapterID), pair.page + 1 < pair.count {
            return max(0, pair.page)
        }
        return 0
    }

    // MARK: - 章节页源解析（优先本地连续前缀，离线可读已下载部分）

    func resolveChapterPages(bookID: Int, chapterID: Int, onlineCount: Int?) -> ResolvedChapterPages? {
        let key = MangaOfflineEntry.makeKey(bookID: bookID, chapterID: chapterID)
        let offline = offlineStore.entry(forKey: key)
        let savedPrefix = offline?.saved ?? 0

        let total: Int
        let offlineOnly: Bool
        if let onlineCount, onlineCount > 0 {
            total = max(onlineCount, savedPrefix)
            offlineOnly = false
        } else if let offline, offline.isComplete {
            total = offline.count
            offlineOnly = true
        } else if savedPrefix > 0 {
            // 离线状态下未下完整话，仍允许阅读已下载的连续前缀部分
            total = savedPrefix
            offlineOnly = true
        } else {
            return nil
        }

        var urls: [String] = []
        urls.reserveCapacity(total)
        for p in 0..<total {
            if p < savedPrefix, let localURL = offlineStore.pageFileURL(forKey: key, page: p) {
                urls.append(localURL.absoluteString)
            } else {
                urls.append(api.pagePath(bookID: bookID, chapterID: chapterID, page: p))
            }
        }

        return ResolvedChapterPages(
            pageURLs: urls,
            totalCount: total,
            offlinePrefixCount: min(savedPrefix, total),
            isFullyOffline: offline?.isComplete ?? false,
            isOfflineOnly: offlineOnly
        )
    }

    // MARK: - 磁盘持久化

    private func loadLocalState() {
        let decoder = JSONDecoder()
        if let data = try? Data(contentsOf: libraryFileURL),
           let list = try? decoder.decode([MangaBook].self, from: data) {
            var dict: [Int: MangaBook] = [:]
            for b in list { dict[b.id] = b }
            booksByID = dict
        }
        if let data = try? Data(contentsOf: pendingOpsFileURL),
           let list = try? decoder.decode([MangaPendingOp].self, from: data) {
            var dict: [String: MangaPendingOp] = [:]
            for op in list { dict[op.queueKey] = op }
            pendingOps = dict
        }
    }

    private func persistLocalState() {
        try? fileManager.createDirectory(at: storageDirectory, withIntermediateDirectories: true)
        let encoder = JSONEncoder()
        encoder.outputFormatting = [.sortedKeys]
        let books = booksByID.values.sorted { $0.id < $1.id }
        if let data = try? encoder.encode(books) {
            try? data.write(to: libraryFileURL, options: .atomic)
        }
        let ops = pendingOps.values.sorted { $0.queueKey < $1.queueKey }
        if let data = try? encoder.encode(ops) {
            try? data.write(to: pendingOpsFileURL, options: .atomic)
        }
    }
}
