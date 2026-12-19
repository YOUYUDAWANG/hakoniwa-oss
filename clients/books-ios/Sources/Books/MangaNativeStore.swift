import Foundation
#if os(macOS)
import AppKit
#else
import UIKit
#endif

enum MangaSourceLang: String, CaseIterable, Identifiable, Codable, Sendable {
    case copy
    case zh
    case ja

    var id: String { rawValue }
    var displayName: String {
        switch self {
        case .copy: return "拷贝漫画"
        case .zh: return "哔哩哔哩漫画"
        case .ja: return "カドコミ"
        }
    }

    var ocrLanguageHint: String {
        switch self {
        case .ja: return "ja"
        case .copy, .zh: return "zh-Hans"
        }
    }
}

struct MangaCatalogResponse: Decodable, Sendable {
    let items: [MangaCatalogBook]
    let more: Bool
}

struct MangaCatalogBook: Decodable, Identifiable, Hashable, Sendable {
    let id: Int
    let title: String
}

struct MangaDetailInfo: Decodable, Hashable, Sendable {
    let author: String?
    let description: String?
    let status: String?

    var statusLabel: String {
        switch status?.uppercased() {
        case "COMPLETED": return "已完结"
        case "ONGOING": return "连载中"
        default: return ""
        }
    }
}

struct MangaChapterListResponse: Decodable, Sendable {
    let items: [MangaChapter]
}

struct MangaChapter: Codable, Identifiable, Hashable, Sendable {
    let id: Int
    let title: String
    let locked: Bool

    var groupName: String {
        if title.range(of: #"^(其他系列|番外|特典)|附[錄录]|附圖|附图|特典"#, options: .regularExpression) != nil {
            return "番外"
        }
        if title.range(of: #"单行本|單行本|第?\d+\s*卷"#, options: .regularExpression) != nil {
            return "单行本"
        }
        return "连载"
    }
}

struct MangaChapterCountResponse: Decodable, Sendable {
    let count: Int
}

struct MangaOfflineChapterRecord: Codable, Identifiable, Hashable, Sendable {
    var bookId: Int
    var bookTitle: String
    var lang: String
    var chapter: MangaChapter
    var totalPages: Int
    var savedPages: Int
    var failedPages: [Int]
    var byteSize: Int64
    var updatedAt: TimeInterval

    var id: String { "\(bookId)/\(chapter.id)" }
    var isComplete: Bool { totalPages > 0 && savedPages >= totalPages && failedPages.isEmpty }
    var sizeMBText: String { String(format: "%.1f MB", Double(byteSize) / 1_048_576.0) }
}

extension MangaTitle.Progress.Chapter {
    func resolve(in chapters: [MangaChapter]) -> MangaChapter? {
        if let id { return chapters.first { $0.id == id && !$0.locked } }
        let matches = chapters.filter { $0.title == title && !$0.locked }
        return matches.count == 1 ? matches.first : nil
    }
}

extension MangaTitle {
    func startPage(for chapter: MangaChapter) -> Int {
        if let p = progress, p.chapter.resolve(in: [chapter]) != nil {
            return max(0, p.page)
        }
        guard let saved = positions?[String(chapter.id)], saved.count == 2,
              saved[0] >= 0, saved[0] < saved[1] else { return 0 }
        return saved[0]
    }
}

private struct MangaSnapshot: Codable {
    let shelf: [Int: MangaTitle]
    let pending: [MangaPendingAction]
}

private struct MangaPendingAction: Codable, Equatable {
    var key: String
    var id: Int
    var title: String
    var lang: String
    var action: String // "pin" | "read" | "mark"
    var enabled: Bool?
    var chapter: MangaTitle.Progress.Chapter?
    var page: Int?
    var count: Int?
    var at: Double?

    func apply(to item: inout MangaTitle) {
        if action == "pin" { item.pinned = enabled; return }
        guard let chapter, let id = chapter.id, let page, let count, let at else { return }
        let progress = MangaTitle.Progress(chapter: chapter, page: page, count: count, at: at)
        if action == "read", at >= (item.progress?.at ?? 0) {
            item.progress = progress
            item.positions = item.positions ?? [:]
            item.positions?[String(id)] = [page, count]
        } else if action == "mark" {
            item.marks = item.marks ?? [:]
            item.marks?["\(id)-\(page)"] = enabled == true ? progress : nil
        }
    }

    func jsonObject() -> [String: Any] {
        var obj: [String: Any] = ["id": id, "title": title, "lang": lang, "action": action]
        if let enabled { obj["enabled"] = enabled }
        if let chapter, let page, let count, let at {
            obj["chapter"] = ["id": chapter.id ?? 0, "title": chapter.title]
            obj["page"] = page
            obj["count"] = count
            obj["at"] = Int64(at)
        }
        return obj
    }
}

@Observable
@MainActor
final class MangaNativeStore {
    static let shared = MangaNativeStore()

    let rootDir: URL
    private let chaptersDir: URL
    private let coversDir: URL
    private let manifestURL: URL
    private let outboxURL: URL
    private let coverCache = NSCache<NSNumber, ShuxiImage>()

    @ObservationIgnored private var shelfRevision = 0
    private(set) var shelfById: [Int: MangaTitle] = [:]
    var downloads: [String: MangaOfflineChapterRecord] = [:]
    private(set) var activeDownloads: Set<String> = []
    var downloadNotice: String = ""
    var selectedLang: MangaSourceLang = MangaSourceLang(rawValue: UserDefaults.standard.string(forKey: "hk.manga.source") ?? "copy") ?? .copy {
        didSet { UserDefaults.standard.set(selectedLang.rawValue, forKey: "hk.manga.source") }
    }
    var autoDownloadAhead: Int = UserDefaults.standard.integer(forKey: "hk.manga.autoDownloadAhead") {
        didSet { UserDefaults.standard.set(autoDownloadAhead, forKey: "hk.manga.autoDownloadAhead") }
    }

    @ObservationIgnored private var pendingOutbox: [MangaPendingAction] = []
    @ObservationIgnored private var flushingOutbox = false
    @ObservationIgnored private var downloadTasks: [String: Task<Void, Never>] = [:]
    @ObservationIgnored private var chapterCache: [Int: [MangaChapter]] = [:]

    init(root: URL? = nil) {
        let base = root ?? BookLocalStore.shared.root.appendingPathComponent("NativeManga", isDirectory: true)
        self.rootDir = base
        self.chaptersDir = base.appendingPathComponent("Chapters", isDirectory: true)
        self.coversDir = base.appendingPathComponent("Covers", isDirectory: true)
        self.manifestURL = base.appendingPathComponent("downloads.json")
        self.outboxURL = base.appendingPathComponent("outbox.json")
        try? FileManager.default.createDirectory(at: chaptersDir, withIntermediateDirectories: true)
        try? FileManager.default.createDirectory(at: coversDir, withIntermediateDirectories: true)
        BookLocalStore.excludeFromBackup(base)
        coverCache.countLimit = 120
        loadManifest()
        if let data = try? Data(contentsOf: outboxURL) {
            if let snapshot = try? JSONDecoder().decode(MangaSnapshot.self, from: data) {
                shelfById = snapshot.shelf
                pendingOutbox = snapshot.pending
            } else if let legacy = try? JSONDecoder().decode([MangaPendingAction].self, from: data) {
                pendingOutbox = legacy
                for op in legacy {
                    var item = shelfById[op.id] ?? MangaTitle(id: op.id, title: op.title, lang: op.lang)
                    op.apply(to: &item)
                    shelfById[op.id] = item
                }
            }
        }
    }
}

// MARK: - 网络请求与跨端进度队列

extension MangaNativeStore {
    func syncShelf(client: LifeClient) async -> [MangaTitle] {
        await flushOutbox(client: client)
        let revision = shelfRevision
        guard let res = try? await client.get("api/books/manga/shelf", as: MangaShelf.self, owner: true),
              revision == shelfRevision, !Task.isCancelled else {
            return Array(shelfById.values)
        }
        var next = [Int: MangaTitle]()
        for var item in res.items {
            if let existing = shelfById[item.id],
               (existing.progress?.at ?? 0) > (item.progress?.at ?? 0) {
                item.progress = existing.progress
                var mergedPos = item.positions ?? [:]
                for (k, v) in existing.positions ?? [:] { mergedPos[k] = v }
                item.positions = mergedPos
            }
            for op in pendingOutbox where op.id == item.id { op.apply(to: &item) }
            next[item.id] = item
        }
        for (id, cached) in shelfById where next[id] == nil && (cached.pinned == true || cached.progress != nil) {
            if pendingOutbox.contains(where: { $0.id == id }) { next[id] = cached }
        }
        if next != shelfById {
            shelfById = next
            saveSnapshot()
        }
        return Array(next.values)
    }

    func fetchCatalog(client: LifeClient, lang: MangaSourceLang, page: Int, query: String) async throws -> MangaCatalogResponse {
        let q = query.trimmingCharacters(in: .whitespacesAndNewlines)
        let allowed = CharacterSet.alphanumerics.union(CharacterSet(charactersIn: "-._~"))
        let escaped = q.addingPercentEncoding(withAllowedCharacters: allowed) ?? ""
        let path = "api/books/manga/catalog/\(lang.rawValue)/\(max(1, page))?q=\(escaped)"
        return try await client.get(path, as: MangaCatalogResponse.self, owner: true)
    }

    func fetchInfo(client: LifeClient, bookId: Int) async throws -> MangaDetailInfo {
        try await client.get("api/books/manga/\(bookId)/info", as: MangaDetailInfo.self, owner: true)
    }

    func fetchChapters(client: LifeClient, bookId: Int) async throws -> [MangaChapter] {
        do {
            let res = try await client.get("api/books/manga/\(bookId)/chapters", as: MangaChapterListResponse.self, owner: true)
            chapterCache[bookId] = res.items
            return res.items
        } catch {
            let local = downloadedChapters(for: bookId)
            if !local.isEmpty {
                return local.map(\.chapter).sorted { $0.id < $1.id }
            }
            if let cached = chapterCache[bookId], !cached.isEmpty {
                return cached
            }
            throw error
        }
    }

    func fetchPageCount(client: LifeClient?, bookId: Int, chapterId: Int) async throws -> Int {
        if let rec = downloads["\(bookId)/\(chapterId)"], rec.totalPages > 0 {
            return rec.totalPages
        }
        guard let client else { throw URLError(.notConnectedToInternet) }
        let res = try await client.get("api/books/manga/\(bookId)/\(chapterId)", as: MangaChapterCountResponse.self, owner: true)
        return res.count
    }

    func loadCoverImage(client: LifeClient, bookId: Int) async -> ShuxiImage? {
        let key = NSNumber(value: bookId)
        if let cached = coverCache.object(forKey: key) { return cached }
        let file = coversDir.appendingPathComponent("\(bookId).img")
        if let data = try? Data(contentsOf: file), let img = ComicDownsampler.decode(data: data, maxPixelDimension: 520) {
            coverCache.setObject(img, forKey: key)
            return img
        }
        guard let (data, _) = try? await client.getMedia("api/books/manga/\(bookId)/cover", owner: true),
              !data.isEmpty,
              let img = ComicDownsampler.decode(data: data, maxPixelDimension: 520) else {
            return nil
        }
        try? data.write(to: file, options: .atomic)
        coverCache.setObject(img, forKey: key)
        return img
    }

    func loadPageData(client: LifeClient?, bookId: Int, chapterId: Int, pageIndex: Int) async throws -> Data {
        let localFile = pageFileURL(bookId: bookId, chapterId: chapterId, pageIndex: pageIndex)
        if let disk = try? Data(contentsOf: localFile), !disk.isEmpty {
            return disk
        }
        guard let client else { throw URLError(.notConnectedToInternet) }
        var lastError: Error?
        for attempt in 0..<2 {
            do {
                let (data, _) = try await client.getMedia("api/books/manga/\(bookId)/\(chapterId)/\(pageIndex)", owner: true)
                guard !data.isEmpty else { throw URLError(.cannotDecodeRawData) }
                return data
            } catch {
                lastError = error
                if attempt == 0 {
                    try? await Task.sleep(for: .milliseconds(350))
                }
            }
        }
        throw lastError ?? URLError(.badServerResponse)
    }

    func togglePin(book: MangaTitle, client: LifeClient?) {
        var cur = shelfById[book.id] ?? book
        let next = !(cur.pinned ?? false)
        cur.pinned = next
        if next && cur.addedAt == nil { cur.addedAt = Date().timeIntervalSince1970 * 1000 }
        shelfById[book.id] = cur
        enqueue(MangaPendingAction(key: "\(book.id)/pin", id: book.id, title: cur.title, lang: cur.lang, action: "pin", enabled: next), client: client)
    }

    func saveProgress(book: MangaTitle, chapter: MangaChapter, page: Int, count: Int, client: LifeClient?) {
        guard count > 0, (0..<count).contains(page), !chapter.locked else { return }
        var cur = shelfById[book.id] ?? book
        if let old = cur.progress, old.chapter.id == chapter.id, old.page == page, old.count == count { return }
        let atMs = (Date().timeIntervalSince1970 * 1000).rounded(.down)
        let chRef = MangaTitle.Progress.Chapter(id: chapter.id, title: chapter.title)
        let prog = MangaTitle.Progress(chapter: chRef, page: page, count: count, at: atMs)
        cur.progress = prog
        var posMap = cur.positions ?? [:]
        posMap[String(chapter.id)] = [page, count]
        cur.positions = posMap
        shelfById[book.id] = cur
        enqueue(MangaPendingAction(
            key: "\(book.id)/read",
            id: book.id, title: cur.title, lang: cur.lang,
            action: "read", enabled: nil, chapter: chRef, page: page, count: count, at: atMs
        ), client: client)
    }

    func toggleBookmark(book: MangaTitle, chapter: MangaChapter, page: Int, count: Int, client: LifeClient?) -> Bool {
        guard count > 0, (0..<count).contains(page) else { return false }
        let markKey = "\(chapter.id)-\(page)"
        var cur = shelfById[book.id] ?? book
        var marks = cur.marks ?? [:]
        let enabling = marks[markKey] == nil
        let atMs = Date().timeIntervalSince1970 * 1000
        let chRef = MangaTitle.Progress.Chapter(id: chapter.id, title: chapter.title)
        if enabling {
            marks[markKey] = MangaTitle.Progress(chapter: chRef, page: page, count: count, at: atMs)
        } else {
            marks.removeValue(forKey: markKey)
        }
        cur.marks = marks
        shelfById[book.id] = cur
        enqueue(MangaPendingAction(
            key: "\(book.id)/mark/\(chapter.id)/\(page)",
            id: book.id, title: cur.title, lang: cur.lang,
            action: "mark", enabled: enabling, chapter: chRef, page: page, count: count, at: atMs
        ), client: client)
        return enabling
    }
}

// MARK: - 离线章节缓存（单页限流退避重试 + 自动预缓后 N 话）

extension MangaNativeStore {
    func downloadedChapters(for bookId: Int) -> [MangaOfflineChapterRecord] {
        downloads.values
            .filter { $0.bookId == bookId && $0.isComplete }
            .sorted { $0.updatedAt > $1.updatedAt }
    }

    func allDownloadRecords() -> [MangaOfflineChapterRecord] {
        downloads.values.sorted { $0.updatedAt > $1.updatedAt }
    }

    func totalDownloadedBytes() -> Int64 {
        downloads.values.reduce(0) { $0 + $1.byteSize }
    }

    func isChapterDownloaded(bookId: Int, chapterId: Int) -> Bool {
        downloads["\(bookId)/\(chapterId)"]?.isComplete ?? false
    }

    func startDownload(book: MangaTitle, chapter: MangaChapter, client: LifeClient, silent: Bool = false) {
        let key = "\(book.id)/\(chapter.id)"
        guard !chapter.locked, downloadTasks[key] == nil else { return }
        if downloads[key]?.isComplete == true { return }

        let task = Task { [weak self] in
            guard let self else { return }
            defer {
                if !Task.isCancelled {
                    self.downloadTasks[key] = nil
                    self.activeDownloads.remove(key)
                }
            }
            await self.runDownload(book: book, chapter: chapter, client: client, silent: silent)
        }
        downloadTasks[key] = task
        activeDownloads.insert(key)
    }

    func pauseDownload(bookId: Int, chapterId: Int) {
        let key = "\(bookId)/\(chapterId)"
        downloadTasks[key]?.cancel()
        downloadTasks[key] = nil
        activeDownloads.remove(key)
    }

    func deleteDownload(bookId: Int, chapterId: Int) {
        pauseDownload(bookId: bookId, chapterId: chapterId)
        let key = "\(bookId)/\(chapterId)"
        downloads.removeValue(forKey: key)
        saveManifest()
        try? FileManager.default.removeItem(at: chapterFolderURL(bookId: bookId, chapterId: chapterId))
    }

    func autoDownloadNextChapters(book: MangaTitle, chapters: [MangaChapter], currentChapter: MangaChapter, client: LifeClient?) {
        guard let client, autoDownloadAhead > 0 else { return }
        guard let curIdx = chapters.firstIndex(where: { $0.id == currentChapter.id }) else { return }
        var scheduled = 0
        for nextIdx in (curIdx + 1)..<chapters.count {
            guard scheduled < autoDownloadAhead else { break }
            let ch = chapters[nextIdx]
            if ch.locked { continue }
            if !isChapterDownloaded(bookId: book.id, chapterId: ch.id) {
                startDownload(book: book, chapter: ch, client: client, silent: true)
            }
            scheduled += 1
        }
    }

    private func runDownload(book: MangaTitle, chapter: MangaChapter, client: LifeClient, silent: Bool) async {
        let key = "\(book.id)/\(chapter.id)"
        do {
            let folder = chapterFolderURL(bookId: book.id, chapterId: chapter.id)
            try FileManager.default.createDirectory(at: folder, withIntermediateDirectories: true)

            var record = downloads[key] ?? MangaOfflineChapterRecord(
                bookId: book.id, bookTitle: book.title, lang: book.lang,
                chapter: chapter, totalPages: 0, savedPages: 0, failedPages: [],
                byteSize: 0, updatedAt: Date().timeIntervalSince1970
            )
            if record.totalPages <= 0 {
                let count = try await fetchPageCount(client: client, bookId: book.id, chapterId: chapter.id)
                guard !Task.isCancelled, count > 0 else { return }
                record.totalPages = count
                downloads[key] = record
                saveManifest()
            }

            let targetIndices = 0..<record.totalPages
            var failed: [Int] = []
            var totalBytes: Int64 = existingFolderBytes(bookId: book.id, chapterId: chapter.id, totalPages: record.totalPages)

            for idx in targetIndices {
                if Task.isCancelled { return }
                let dest = pageFileURL(bookId: book.id, chapterId: chapter.id, pageIndex: idx)
                if FileManager.default.fileExists(atPath: dest.path) { continue }

                var fetched: Data? = nil
                for attempt in 0..<3 {
                    if Task.isCancelled { return }
                    if let (data, _) = try? await client.getMedia("api/books/manga/\(book.id)/\(chapter.id)/\(idx)", owner: true),
                       !data.isEmpty {
                        fetched = data
                        break
                    }
                    let delayMs = 450 * (attempt + 1)
                    try? await Task.sleep(for: .milliseconds(delayMs))
                }

                guard !Task.isCancelled else { return }
                if let data = fetched, (try? data.write(to: dest, options: .atomic)) != nil {
                    totalBytes += Int64(data.count)
                    record.savedPages += 1
                    record.byteSize = totalBytes
                    record.updatedAt = Date().timeIntervalSince1970
                    downloads[key] = record
                    saveManifest()
                } else {
                    failed.append(idx)
                }
            }

            guard !Task.isCancelled else { return }
            record.failedPages = failed
            record.savedPages = countExistingPages(bookId: book.id, chapterId: chapter.id, totalPages: record.totalPages)
            record.byteSize = existingFolderBytes(bookId: book.id, chapterId: chapter.id, totalPages: record.totalPages)
            record.updatedAt = Date().timeIntervalSince1970
            downloads[key] = record
            saveManifest()

            if !silent {
                downloadNotice = failed.isEmpty
                    ? "\(chapter.title) 已下载"
                    : "\(chapter.title) 有 \(failed.count) 页拉取失败，可点重试"
            }
        } catch {
            if !silent && !Task.isCancelled {
                downloadNotice = "下载中断：\(error.localizedDescription)"
            }
        }
    }

    private func chapterFolderURL(bookId: Int, chapterId: Int) -> URL {
        chaptersDir.appendingPathComponent("\(bookId)_\(chapterId)", isDirectory: true)
    }

    private func pageFileURL(bookId: Int, chapterId: Int, pageIndex: Int) -> URL {
        chapterFolderURL(bookId: bookId, chapterId: chapterId).appendingPathComponent(String(format: "p_%04d.img", pageIndex))
    }

    private func countExistingPages(bookId: Int, chapterId: Int, totalPages: Int) -> Int {
        (0..<max(0, totalPages)).filter {
            FileManager.default.fileExists(atPath: pageFileURL(bookId: bookId, chapterId: chapterId, pageIndex: $0).path)
        }.count
    }

    private func existingFolderBytes(bookId: Int, chapterId: Int, totalPages: Int) -> Int64 {
        (0..<max(0, totalPages)).reduce(Int64(0)) { acc, idx in
            let path = pageFileURL(bookId: bookId, chapterId: chapterId, pageIndex: idx).path
            let sz = (try? FileManager.default.attributesOfItem(atPath: path)[.size] as? NSNumber)?.int64Value ?? 0
            return acc + sz
        }
    }

    private func enqueue(_ action: MangaPendingAction, client: LifeClient?) {
        shelfRevision &+= 1
        if let idx = pendingOutbox.firstIndex(where: { $0.key == action.key }) {
            pendingOutbox[idx] = action
        } else {
            pendingOutbox.append(action)
        }
        saveSnapshot()
        if let client {
            Task { await flushOutbox(client: client) }
        }
    }

    func flushOutbox(client: LifeClient) async {
        guard !flushingOutbox, !pendingOutbox.isEmpty else { return }
        flushingOutbox = true
        defer { flushingOutbox = false }
        while let head = pendingOutbox.first {
            do {
                _ = try await client.postData("api/books/manga/shelf/\(head.id)", json: head.jsonObject(), owner: true)
                // While awaiting the response a later page can replace this operation in place.
                if pendingOutbox.first == head {
                    pendingOutbox.removeFirst()
                    shelfRevision &+= 1
                    saveSnapshot()
                }
            } catch {
                break
            }
        }
    }

    private func loadManifest() {
        guard let data = try? Data(contentsOf: manifestURL),
              let list = try? JSONDecoder().decode([MangaOfflineChapterRecord].self, from: data) else { return }
        var map = [String: MangaOfflineChapterRecord]()
        for rec in list { map[rec.id] = rec }
        downloads = map
    }

    private func saveManifest() {
        if let data = try? JSONEncoder().encode(Array(downloads.values)) {
            try? data.write(to: manifestURL, options: .atomic)
        }
    }

    private func saveSnapshot() {
        // One atomic write keeps the local reading position and the sync queue consistent.
        do {
            let data = try JSONEncoder().encode(MangaSnapshot(shelf: shelfById, pending: pendingOutbox))
            try data.write(to: outboxURL, options: .atomic)
        } catch {
            downloadNotice = "未能保存漫画记录，请检查剩余空间"
        }
    }
}
