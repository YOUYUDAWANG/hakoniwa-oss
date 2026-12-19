import Foundation

enum BookLocalError: LocalizedError, Equatable {
    case empty
    case htmlPage
    case badSignature(String)
    case http(Int)
    case tooLarge
    case localFileMissing

    var errorDescription: String? {
        switch self {
        case .tooLarge: return "文件超过 200 MB"
        case .empty: return "下载到的文件是空的"
        case .htmlPage: return "下载到的是网页而不是书（登录过期或服务器出错）"
        case let .badSignature(ext): return "文件不像一本 \(ext.uppercased()) 电子书，没有存"
        case let .http(code): return code == 404 ? "服务器上这本书的文件已经不在了" : "下载失败（\(code)）"
        case .localFileMissing: return "本机导入的书文件已丢失，请重新导入"
        }
    }
}

/// 本机永久书库。
///
/// 书放在 `Documents/HakoniwaBooks/{bookId}.{ext}`：Documents 不会被系统在存储紧张时清掉（Caches 会，苹果图书的「已下载」就是这样丢的），
/// 同时标 `isExcludedFromBackup`，不占 iCloud 备份额度。只有用户自己点「删除本机缓存」才会删。
/// 封面是可再生的，放 `Caches/BookCovers/`；离线进度队列放 Application Support。
final class BookLocalStore: @unchecked Sendable {
    static let shared = BookLocalStore()

    /// 原生与 foliate-js 直读支持的全部格式（PDF 由 PDFKit 原生承载，CBZ 由原生图片漫画阅读器承载，TXT 通过无损虚拟 EPUB 直读）。
    static let readerExts: Set<String> = ["epub", "pdf", "mobi", "azw3", "azw", "fb2", "fbz", "cbz", "txt"]

    static let uploadExts = ["epub", "pdf", "txt", "mobi", "azw3", "fb2", "cbz"]
    static let uploadMaxBytes = 200 * 1024 * 1024

    let root: URL
    let coversDir: URL
    let pendingURL: URL
    var enhancementsDir: URL { root.appendingPathComponent("Enhancements", isDirectory: true) }
    var ttsCacheDir: URL { coversDir.deletingLastPathComponent().appendingPathComponent("BookTTSAudio", isDirectory: true) }
    private let includeExternalCacheDirs: Bool
    private let fm: FileManager
    private let lock = NSLock()

    init(root: URL? = nil, coversDir: URL? = nil, pendingURL: URL? = nil, fileManager: FileManager = .default) {
        fm = fileManager
        self.includeExternalCacheDirs = (root == nil || coversDir != nil)
        let caches = fileManager.urls(for: .cachesDirectory, in: .userDomainMask).first ?? fileManager.temporaryDirectory
        let support = fileManager.urls(for: .applicationSupportDirectory, in: .userDomainMask).first ?? fileManager.temporaryDirectory
        #if os(macOS)
        // macOS 不碰 ~/Documents（避免触发 TCC 权限弹窗和污染用户文稿目录），统一放在 Application Support/Shuxi 下。
        let appBase = support.appendingPathComponent("Shuxi", isDirectory: true)
        self.root = root ?? appBase.appendingPathComponent("HakoniwaBooks", isDirectory: true)
        self.coversDir = coversDir ?? caches.appendingPathComponent("example.com/BookCovers", isDirectory: true)
        self.pendingURL = pendingURL ?? appBase.appendingPathComponent("PendingProgress.json")
        #else
        let docs = fileManager.urls(for: .documentDirectory, in: .userDomainMask).first ?? fileManager.temporaryDirectory
        self.root = root ?? docs.appendingPathComponent("HakoniwaBooks", isDirectory: true)
        self.coversDir = coversDir ?? caches.appendingPathComponent("BookCovers", isDirectory: true)
        self.pendingURL = pendingURL ?? support.appendingPathComponent("HakoniwaBooksPendingProgress.json")
        #endif
        ensureRoot()
    }

    // MARK: - 路径

    static func sanitizedExt(_ raw: String) -> String {
        let clean = raw.lowercased().filter { $0.isLetter || $0.isNumber }
        return clean.isEmpty ? "epub" : String(clean.prefix(8))
    }

    @discardableResult
    func ensureRoot() -> URL {
        if !fm.fileExists(atPath: root.path) {
            try? fm.createDirectory(at: root, withIntermediateDirectories: true)
        }
        Self.excludeFromBackup(root)
        return root
    }

    func localURL(for bookId: Int, ext: String) -> URL {
        root.appendingPathComponent("\(bookId).\(Self.sanitizedExt(ext))")
    }

    func enhancementURL(for bookId: Int) -> URL {
        enhancementsDir.appendingPathComponent("\(bookId).json")
    }

    private func legacyEnhancementURL(for bookId: Int) -> URL {
        coversDir.appendingPathComponent("\(bookId)-enhancements.json")
    }

    static func enhancementCacheKey(chapter: Int, aidMode: String, furiganaMode: String, spoilerMode: String) -> String {
        "\(chapter):\(aidMode):\(furiganaMode):\(spoilerMode)"
    }

    func loadEnhancementStore(bookId: Int) -> [String: BookChapterEnhancement] {
        let primary = enhancementURL(for: bookId)
        if let data = try? Data(contentsOf: primary),
           let dict = try? LifeJSON.decode([String: BookChapterEnhancement].self, from: data) {
            return dict
        }
        if let data = try? Data(contentsOf: legacyEnhancementURL(for: bookId)),
           let dict = try? LifeJSON.decode([String: BookChapterEnhancement].self, from: data) {
            return dict
        }
        return [:]
    }

    func loadEnhancement(
        bookId: Int,
        chapter: Int,
        aidMode: String = "adaptive",
        furiganaMode: String = "smart",
        spoilerMode: String = "protect"
    ) -> BookChapterEnhancement? {
        let key = Self.enhancementCacheKey(chapter: chapter, aidMode: aidMode, furiganaMode: furiganaMode, spoilerMode: spoilerMode)
        return loadEnhancementStore(bookId: bookId)[key]
    }

    func saveEnhancement(
        _ enh: BookChapterEnhancement,
        bookId: Int,
        aidMode: String = "adaptive",
        furiganaMode: String = "smart",
        spoilerMode: String? = nil
    ) {
        var all = loadEnhancementStore(bookId: bookId)
        let effSpoiler = spoilerMode ?? enh.spoilerBoundary.spoilerMode
        let key = Self.enhancementCacheKey(
            chapter: enh.chapterIndex,
            aidMode: aidMode,
            furiganaMode: furiganaMode,
            spoilerMode: effSpoiler.isEmpty ? "protect" : effSpoiler
        )
        all[key] = enh
        writeEnhancementStore(all, bookId: bookId)
    }

    func saveEnhancementBundle(
        _ bundle: BookEnhancementBundle,
        aidMode: String = "adaptive",
        furiganaMode: String = "smart"
    ) {
        guard bundle.bookId > 0, !bundle.chapters.isEmpty else { return }
        var all = loadEnhancementStore(bookId: bundle.bookId)
        let effSpoiler = bundle.spoilerBoundary.spoilerMode.isEmpty ? "protect" : bundle.spoilerBoundary.spoilerMode
        for ch in bundle.chapters {
            let key = Self.enhancementCacheKey(
                chapter: ch.chapterIndex,
                aidMode: aidMode,
                furiganaMode: furiganaMode,
                spoilerMode: effSpoiler
            )
            all[key] = ch
        }
        writeEnhancementStore(all, bookId: bundle.bookId)
    }

    private func writeEnhancementStore(_ all: [String: BookChapterEnhancement], bookId: Int) {
        let dir = enhancementsDir
        if !fm.fileExists(atPath: dir.path) {
            try? fm.createDirectory(at: dir, withIntermediateDirectories: true)
            Self.excludeFromBackup(dir)
        }
        let target = enhancementURL(for: bookId)
        if let data = try? JSONEncoder().encode(all) {
            try? data.write(to: target, options: .atomic)
            Self.excludeFromBackup(target)
        }
    }

    func clearEnhancements(bookId: Int) {
        try? fm.removeItem(at: enhancementURL(for: bookId))
        try? fm.removeItem(at: legacyEnhancementURL(for: bookId))
    }

    func isDownloaded(bookId: Int, ext: String) -> Bool {
        (localSize(bookId: bookId, ext: ext) ?? 0) > 0
    }

    func localSize(bookId: Int, ext: String) -> Int64? {
        let url = localURL(for: bookId, ext: ext)
        guard let attrs = try? fm.attributesOfItem(atPath: url.path) else { return nil }
        return (attrs[.size] as? NSNumber)?.int64Value
    }

    func deleteLocal(bookId: Int, ext: String) {
        let clean = Self.sanitizedExt(ext)
        try? fm.removeItem(at: localURL(for: bookId, ext: clean))
        try? fm.removeItem(at: partURL(bookId: bookId, ext: clean))
        if clean == "txt" {
            try? fm.removeItem(at: localURL(for: bookId, ext: "epub"))
            try? fm.removeItem(at: partURL(bookId: bookId, ext: "epub"))
        }
    }

    func removeBook(bookId: Int, ext: String) {
        deleteLocal(bookId: bookId, ext: ext)
        clearEnhancements(bookId: bookId)
        try? fm.removeItem(at: coverURL(bookId: bookId))
        removePending(bookId: bookId)
    }

    /// 文件从系统文档选择器拿到，先协调读取并复制一份，供上传和本机缓存共用。
    static func copyImportedFile(_ source: URL, to target: URL) throws {
        var coordinationError: NSError?
        var copyError: Error?
        NSFileCoordinator().coordinate(readingItemAt: source, options: [], error: &coordinationError) { readable in
            do {
                let size = try readable.resourceValues(forKeys: [.fileSizeKey]).fileSize ?? 0
                guard (1...uploadMaxBytes).contains(size) else {
                    throw size == 0 ? BookLocalError.empty : BookLocalError.tooLarge
                }
                try FileManager.default.copyItem(at: readable, to: target)
            } catch {
                copyError = error
            }
        }
        if let error = copyError ?? coordinationError { throw error }
    }

    /// 写到临时文件，上传大文件时只需保留一块缓冲区。
    static func writeMultipart(source: URL, filename: String, to target: URL, boundary: String) throws {
        let filename = filename.replacingOccurrences(of: "\\", with: "_")
            .replacingOccurrences(of: "\r", with: "_")
            .replacingOccurrences(of: "\n", with: "_")
            .replacingOccurrences(of: "\"", with: "_")
        let header = "--\(boundary)\r\nContent-Disposition: form-data; name=\"file\"; filename=\"\(filename)\"\r\nContent-Type: application/octet-stream\r\n\r\n"
        try Data(header.utf8).write(to: target)
        let input = try FileHandle(forReadingFrom: source)
        defer { try? input.close() }
        let output = try FileHandle(forWritingTo: target)
        defer { try? output.close() }
        try output.seekToEnd()
        while let chunk = try input.read(upToCount: 1024 * 1024), !chunk.isEmpty {
            try output.write(contentsOf: chunk)
        }
        try output.write(contentsOf: Data("\r\n--\(boundary)--\r\n".utf8))
    }

    /// 本机书库及全部附属缓存目录（增强/字体/听书音频/封面/漫画）的总大小（字节）。
    func totalSize() -> Int64 {
        let baseParent = root.deletingLastPathComponent()
        var rawDirs: [URL] = [
            root,
            enhancementsDir,
            baseParent.appendingPathComponent("Enhancements", isDirectory: true),
            baseParent.appendingPathComponent("Fonts", isDirectory: true),
            baseParent.appendingPathComponent("BookTTSAudio", isDirectory: true),
            baseParent.appendingPathComponent("CoverCache", isDirectory: true),
            baseParent.appendingPathComponent("NativeManga", isDirectory: true),
        ]
        if includeExternalCacheDirs {
            rawDirs.append(coversDir)
            rawDirs.append(ttsCacheDir)
        }
        // 去重并过滤已被父目录包含的子目录（例如 root/Enhancements 已在 root 下），避免重复累加；
        // 同时准确覆盖 iOS 的 Caches/BookCovers 与 Caches/BookTTSAudio。
        let normalized = rawDirs
            .map { $0.standardizedFileURL }
            .sorted { $0.path.count < $1.path.count }
        var effectiveDirs: [URL] = []
        for dir in normalized {
            let path = dir.path
            guard fm.fileExists(atPath: path) else { continue }
            let alreadyCovered = effectiveDirs.contains { parent in
                let p = parent.path
                return path == p || path.hasPrefix(p.hasSuffix("/") ? p : p + "/")
            }
            if !alreadyCovered {
                effectiveDirs.append(dir)
            }
        }
        var total: Int64 = 0
        for dir in effectiveDirs {
            guard let en = fm.enumerator(
                at: dir,
                includingPropertiesForKeys: [.isRegularFileKey, .fileSizeKey],
                options: [.skipsHiddenFiles]
            ) else { continue }
            for case let url as URL in en {
                guard url.pathExtension != "part" else { continue }
                guard let rv = try? url.resourceValues(forKeys: [.isRegularFileKey, .fileSizeKey]),
                      rv.isRegularFile == true else { continue }
                total += Int64(rv.fileSize ?? 0)
            }
        }
        return total
    }

    /// 将本机 `.txt` 原文件无损打包成标准 EPUB 3 放入 `{bookId}.epub`，
    /// 使本地导入与离线 `.txt` 可直接走 foliate-js 与离线听书，不再依赖服务端虚拟转换。
    @discardableResult
    func ensureVirtualEPUBForLocalTXT(
        bookId: Int,
        title: String,
        authors: String = "",
        language: String = ""
    ) throws -> URL {
        let epubURL = localURL(for: bookId, ext: "epub")
        if isDownloaded(bookId: bookId, ext: "epub") {
            return epubURL
        }
        let txtURL = localURL(for: bookId, ext: "txt")
        guard fm.fileExists(atPath: txtURL.path) else {
            throw BookLocalError.localFileMissing
        }
        let raw = try Data(contentsOf: txtURL)
        guard !raw.isEmpty else { throw BookLocalError.empty }
        let epubData = BookLocalTXTConverter.buildVirtualEPUB(
            raw: raw,
            title: title,
            authors: authors,
            language: language
        )
        let tmp = fm.temporaryDirectory.appendingPathComponent("local-txt-\(UUID().uuidString).epub")
        try epubData.write(to: tmp, options: .atomic)
        defer { try? fm.removeItem(at: tmp) }
        return try install(tempFile: tmp, bookId: bookId, ext: "epub", verifyArchive: true)
    }

    private func partURL(bookId: Int, ext: String) -> URL {
        root.appendingPathComponent("\(bookId).\(Self.sanitizedExt(ext)).part")
    }

    static func excludeFromBackup(_ url: URL) {
        var target = url
        var rv = URLResourceValues()
        rv.isExcludedFromBackup = true
        try? target.setResourceValues(rv)
    }

    // MARK: - 校验与落盘

    /// 认文件头：EPUB/CBZ/FBZ 是 zip（`PK\x03\x04`），MOBI/AZW3 在第 60 字节有 `BOOKMOBI`，FB2 是 XML。
    /// 任何格式只要开头像 HTML（登录页、错误页）就拒收。
    static func validate(head: Data, ext: String) throws {
        guard !head.isEmpty else { throw BookLocalError.empty }
        let e = sanitizedExt(ext)
        let prefix = String(decoding: head.prefix(512), as: UTF8.self)
            .trimmingCharacters(in: .whitespacesAndNewlines)
            .lowercased()
        if prefix.hasPrefix("<!doctype html") || prefix.hasPrefix("<html") || prefix.hasPrefix("{\"error\"") {
            throw BookLocalError.htmlPage
        }
        let bytes = [UInt8](head.prefix(68))
        let isZip = bytes.count >= 4 && bytes[0] == 0x50 && bytes[1] == 0x4B && bytes[2] == 0x03 && bytes[3] == 0x04
        switch e {
        case "epub", "cbz", "fbz", "zip":
            guard isZip else { throw BookLocalError.badSignature(e) }
        case "mobi", "azw3", "azw":
            guard bytes.count >= 68, String(decoding: bytes[60..<68], as: UTF8.self) == "BOOKMOBI" else {
                throw BookLocalError.badSignature(e)
            }
        case "fb2":
            guard prefix.hasPrefix("<?xml") || prefix.contains("<fictionbook") else { throw BookLocalError.badSignature(e) }
        case "pdf":
            guard bytes.count >= 5, bytes[0] == 0x25, bytes[1] == 0x50, bytes[2] == 0x44, bytes[3] == 0x46 else {
                throw BookLocalError.badSignature(e)
            }
        default:
            break
        }
    }

    /// 把临时文件校验后原子地放到最终位置：先挪成 `.part`，读文件头校验，再一次 rename 换上。
    /// `verifyArchive` 开启时对 EPUB/CBZ 额外校验 ZIP 中央目录完整性，避免截断下载顶掉已有可读副本。
    @discardableResult
    func install(tempFile: URL, bookId: Int, ext: String, verifyArchive: Bool = false) throws -> URL {
        ensureRoot()
        let part = partURL(bookId: bookId, ext: ext)
        let final = localURL(for: bookId, ext: ext)
        try? fm.removeItem(at: part)
        try fm.moveItem(at: tempFile, to: part)
        do {
            let handle = try FileHandle(forReadingFrom: part)
            let head = (try? handle.read(upToCount: 1024)) ?? Data()
            try? handle.close()
            try Self.validate(head: head, ext: ext)
            let cleanExt = Self.sanitizedExt(ext)
            if verifyArchive, cleanExt == "epub" || cleanExt == "cbz" {
                guard BookEpubStreamArchive.open(fileURL: part) != nil else {
                    throw BookLocalError.badSignature(cleanExt)
                }
            }
        } catch {
            try? fm.removeItem(at: part)
            throw error
        }
        if fm.fileExists(atPath: final.path) {
            _ = try fm.replaceItemAt(final, withItemAt: part)
        } else {
            try fm.moveItem(at: part, to: final)
        }
        Self.excludeFromBackup(final)
        return final
    }

    /// 带鉴权下载到本机永久书库，`progress` 在主线程回调 0…1。
    func download(book: LibraryBook, client: LifeClient, progress: @escaping @MainActor (Double) -> Void) async throws -> URL {
        let targetExt = book.readerExt
        let path = book.localExt == "txt" ? "api/books/\(book.id)/ebook"
            : (book.downloadUrl.isEmpty ? "api/books/\(book.id)/file" : book.downloadUrl)
        var req = try client.buildRequest(path, method: "GET", body: nil, owner: true, accept: "*/*", contentType: nil)
        req.timeoutInterval = 600
        let config = URLSessionConfiguration.ephemeral
        config.httpShouldSetCookies = false
        config.timeoutIntervalForRequest = 120
        let session = URLSession(configuration: config)
        defer { session.finishTasksAndInvalidate() }
        let tracker = BookDownloadProgress(progress)
        let (temp, response) = try await session.download(for: req, delegate: tracker)
        let code = (response as? HTTPURLResponse)?.statusCode ?? 0
        guard (200..<300).contains(code) else {
            try? fm.removeItem(at: temp)
            throw BookLocalError.http(code)
        }
        let mime = ((response as? HTTPURLResponse)?.value(forHTTPHeaderField: "Content-Type") ?? "").lowercased()
        if mime.hasPrefix("text/html") {
            try? fm.removeItem(at: temp)
            throw BookLocalError.htmlPage
        }
        let expected = response.expectedContentLength
        if expected > 0 {
            let actual = Int64((try? fm.attributesOfItem(atPath: temp.path)[.size] as? NSNumber)?.int64Value ?? 0)
            if actual < expected {
                try? fm.removeItem(at: temp)
                throw BookLocalError.badSignature(targetExt)
            }
        }
        let url = try install(tempFile: temp, bookId: book.id, ext: targetExt, verifyArchive: true)
        await progress(1)
        return url
    }

    // MARK: - 封面磁盘缓存

    func coverURL(bookId: Int) -> URL { coversDir.appendingPathComponent("\(bookId).img") }

    func cachedCover(bookId: Int) -> Data? {
        try? Data(contentsOf: coverURL(bookId: bookId))
    }

    func saveCover(_ data: Data, bookId: Int) {
        if !fm.fileExists(atPath: coversDir.path) {
            try? fm.createDirectory(at: coversDir, withIntermediateDirectories: true)
        }
        try? data.write(to: coverURL(bookId: bookId), options: .atomic)
    }

    // MARK: - 离线进度队列

    func pendingProgress() -> [Int: PendingBookProgress] {
        lock.lock(); defer { lock.unlock() }
        return readPending()
    }

    func enqueue(_ p: PendingBookProgress) {
        lock.lock(); defer { lock.unlock() }
        var all = readPending()
        if var existing = all[p.bookId] {
            existing.merge(p)
            all[p.bookId] = existing
        } else {
            all[p.bookId] = p
        }
        writePending(all)
    }

    /// 报上去之后把这一条扣掉：只扣掉已报的秒数；报的期间如果又有新位置，留着下次报并把基线推进到刚确认的位置。
    /// `clearsRevision` 为真表示这一条已经定下位置（比如用户选了「留在这台设备」），
    /// 秒数扣完就整条出队列，不再留一条秒数为零的空条目反复补传。
    func acknowledge(_ sent: PendingBookProgress, seconds: Int, clearsRevision: Bool = false, confirmedCfi: String? = nil) {
        lock.lock(); defer { lock.unlock() }
        var all = readPending()
        guard var cur = all[sent.bookId] else { return }
        let sameRevision = cur.updatedAt == sent.updatedAt && cur.cfi == sent.cfi && cur.prefs == sent.prefs
        cur.pendingSeconds = max(0, cur.pendingSeconds - Double(seconds))
        let done = clearsRevision || (sameRevision && cur.pendingSeconds < Double(PendingBookProgress.minReportSeconds))
        if done {
            all[sent.bookId] = nil
        } else {
            if let confirmedCfi, !confirmedCfi.isEmpty {
                cur.baseCfi = confirmedCfi
            }
            all[sent.bookId] = cur
        }
        writePending(all)
    }

    /// 位置冲突被服务端退回时：若在途期间没有新的翻页/设置改动，直接清掉被退回的这一条避免循环碰撞；
    /// 若在途期间用户又翻到了新页，则保留新页与尚未计数的阅读时长，只扣掉服务端本次已累加的秒数。
    func resolveConflict(sent: PendingBookProgress, countedSeconds: Int) {
        lock.lock(); defer { lock.unlock() }
        var all = readPending()
        guard var cur = all[sent.bookId] else { return }
        let sameRevision = cur.updatedAt == sent.updatedAt && cur.cfi == sent.cfi && cur.prefs == sent.prefs
        if sameRevision {
            all[sent.bookId] = nil
        } else {
            cur.pendingSeconds = max(0, cur.pendingSeconds - Double(countedSeconds))
            all[sent.bookId] = cur
        }
        writePending(all)
    }

    func transferProgress(from localId: Int, to serverId: Int) {
        lock.lock(); defer { lock.unlock() }
        var all = readPending()
        guard var p = all.removeValue(forKey: localId) else { return }
        p.bookId = serverId
        if var other = all[serverId] {
            if other.updatedAt > p.updatedAt { swap(&other, &p) }
            other.merge(p)
            p = other
        }
        all[serverId] = p
        writePending(all)
    }

    func removePending(bookId: Int) {
        lock.lock(); defer { lock.unlock() }
        var all = readPending()
        all[bookId] = nil
        writePending(all)
    }

    private func readPending() -> [Int: PendingBookProgress] {
        guard let data = try? Data(contentsOf: pendingURL),
              let list = try? JSONDecoder().decode([PendingBookProgress].self, from: data) else { return [:] }
        return Dictionary(list.map { ($0.bookId, $0) }, uniquingKeysWith: { a, _ in a })
    }

    private func writePending(_ all: [Int: PendingBookProgress]) {
        let dir = pendingURL.deletingLastPathComponent()
        if !fm.fileExists(atPath: dir.path) {
            try? fm.createDirectory(at: dir, withIntermediateDirectories: true)
        }
        if all.isEmpty {
            try? fm.removeItem(at: pendingURL)
            return
        }
        let list = all.values.sorted { $0.bookId < $1.bookId }
        if let data = try? JSONEncoder().encode(list) {
            try? data.write(to: pendingURL, options: .atomic)
        }
    }
}

/// 把 URLSession 的下载进度转给界面。
private final class BookDownloadProgress: NSObject, URLSessionTaskDelegate, @unchecked Sendable {
    private let onProgress: @MainActor (Double) -> Void
    private var observation: NSKeyValueObservation?

    init(_ onProgress: @escaping @MainActor (Double) -> Void) {
        self.onProgress = onProgress
    }

    func urlSession(_ session: URLSession, didCreateTask task: URLSessionTask) {
        observation = task.progress.observe(\.fractionCompleted, options: [.new]) { [onProgress] prog, _ in
            let value = prog.fractionCompleted
            Task { @MainActor in onProgress(value) }
        }
    }
}

/// 纯 Swift 无依赖的本机 TXT → EPUB 3 打包器（对齐服务端 `build_virtual_epub_from_txt`）。
/// 使用标准 ZIP_STORED（无压缩 + IEEE CRC-32），与 `BookEpubStreamArchive` 和 `foliate-js` 完全兼容。
enum BookLocalTXTConverter {
    static func decodeText(_ raw: Data) -> String {
        if raw.starts(with: [0xEF, 0xBB, 0xBF]), let s = String(data: raw.dropFirst(3), encoding: .utf8) {
            return s
        }
        if raw.starts(with: [0xFF, 0xFE]) || raw.starts(with: [0xFE, 0xFF]),
           let s = String(data: raw, encoding: .utf16) {
            return s
        }
        if let s = String(data: raw, encoding: .utf8) { return s }
        let gb18030 = String.Encoding(rawValue: CFStringConvertEncodingToNSStringEncoding(CFStringEncoding(CFStringEncodings.GB_18030_2000.rawValue)))
        if let s = String(data: raw, encoding: gb18030) { return s }
        if let s = String(data: raw, encoding: .shiftJIS) { return s }
        return String(decoding: raw, as: UTF8.self)
    }

    static func detectLanguage(_ text: String, hinted: String) -> String {
        let h = hinted.trimmingCharacters(in: .whitespacesAndNewlines).lowercased()
        if h.hasPrefix("ja") { return "ja" }
        if h.hasPrefix("zh") { return "zh" }
        if h.hasPrefix("en") { return "en" }
        let sample = String(text.prefix(4000))
        if sample.range(of: #"[\u3040-\u30ff]"#, options: .regularExpression) != nil { return "ja" }
        if sample.range(of: #"[\u4e00-\u9fff]"#, options: .regularExpression) != nil { return "zh" }
        return "en"
    }

    static func splitChapters(_ text: String, fallbackTitle: String) -> [(title: String, paragraphs: [String])] {
        let normalized = text
            .replacingOccurrences(of: "\r\n", with: "\n")
            .replacingOccurrences(of: "\r", with: "\n")
        let lines = normalized.components(separatedBy: "\n")
        let headingRx = try? NSRegularExpression(
            pattern: #"^\s*(?:第[0-9零一二三四五六七八九十百千万两]+[章节回卷部集話话]|Chapter\s+\d+|CHAPTER\s+\d+|プロローグ|エピローグ|序章|終章|终章|尾声|番外).*$"#
        )

        var chapters: [(title: String, paragraphs: [String])] = []
        var curTitle = fallbackTitle.isEmpty ? "正文" : fallbackTitle
        var curParas: [String] = []
        var curChars = 0

        func flushCurrent() {
            if !curParas.isEmpty {
                chapters.append((curTitle, curParas))
                curParas = []
                curChars = 0
            }
        }

        for rawLine in lines {
            let line = rawLine.trimmingCharacters(in: .whitespacesAndNewlines)
            guard !line.isEmpty else { continue }
            let ns = line as NSString
            let isHeading = line.count <= 48 && headingRx?.firstMatch(in: line, range: NSRange(location: 0, length: ns.length)) != nil
            if isHeading && (!curParas.isEmpty || chapters.isEmpty) {
                if !curParas.isEmpty { flushCurrent() }
                curTitle = line
                continue
            }
            curParas.append(line)
            curChars += line.count
            if curChars >= 8000 {
                flushCurrent()
                curTitle = "第 \(chapters.count + 1) 节"
            }
        }
        flushCurrent()

        if chapters.isEmpty {
            let body = normalized.trimmingCharacters(in: .whitespacesAndNewlines)
            return [(fallbackTitle.isEmpty ? "正文" : fallbackTitle, body.isEmpty ? ["（空白文本）"] : [body])]
        }
        return chapters
    }

    static func buildVirtualEPUB(raw: Data, title: String, authors: String = "", language: String = "") -> Data {
        let text = decodeText(raw)
        let lang = detectLanguage(text, hinted: language)
        let cleanTitle = title.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty ? "未命名文本" : title.trimmingCharacters(in: .whitespacesAndNewlines)
        let chapters = splitChapters(text, fallbackTitle: cleanTitle)
        let safeTitle = xmlEscape(cleanTitle)
        let safeAuthor = xmlEscape(authors.trimmingCharacters(in: .whitespacesAndNewlines))
        let isVert = (lang == "ja")
        let css = isVert
            ? "html { writing-mode: vertical-rl; -webkit-writing-mode: vertical-rl; line-break: strict; }\nbody { font-family: serif; line-height: 1.85; }\n"
            : "body { line-height: 1.8; }\np { margin: 0 0 0.85em; text-indent: 0; }\n"

        var entries: [(name: String, data: Data)] = []
        entries.append(("mimetype", Data("application/epub+zip".utf8)))
        entries.append((
            "META-INF/container.xml",
            Data("""
            <?xml version="1.0" encoding="utf-8"?>
            <container version="1.0" xmlns="urn:oasis:names:tc:opendocument:xmlns:container">
            <rootfiles><rootfile full-path="OEBPS/content.opf" media-type="application/oebps-package+xml"/></rootfiles>
            </container>
            """.utf8)
        ))

        var manifestItems = [
            #"<item id="css" href="style.css" media-type="text/css"/>"#,
            #"<item id="nav" href="nav.xhtml" media-type="application/xhtml+xml" properties="nav"/>"#,
        ]
        var spineItems: [String] = []
        var navLinks: [String] = []

        for (idx, chapter) in chapters.enumerated() {
            let href = String(format: "ch_%04d.xhtml", idx)
            let safeChTitle = xmlEscape(chapter.title)
            manifestItems.append(#"<item id="c\#(idx)" href="\#(href)" media-type="application/xhtml+xml"/>"#)
            spineItems.append(#"<itemref idref="c\#(idx)"/>"#)
            navLinks.append("<li><a href=\"\(href)\">\(safeChTitle)</a></li>")
            let pXML = chapter.paragraphs.map { "<p>\(xmlEscape($0))</p>" }.joined(separator: "\n")
            let xhtml = """
            <?xml version="1.0" encoding="utf-8"?>
            <html xmlns="http://www.w3.org/1999/xhtml" xml:lang="\(xmlEscape(lang))">
            <head><title>\(safeChTitle)</title><link rel="stylesheet" href="style.css"/></head>
            <body><h2>\(safeChTitle)</h2>
            \(pXML)
            </body></html>
            """
            entries.append(("OEBPS/\(href)", Data(xhtml.utf8)))
        }

        entries.append(("OEBPS/style.css", Data(css.utf8)))
        let navHTML = """
        <?xml version="1.0" encoding="utf-8"?>
        <html xmlns="http://www.w3.org/1999/xhtml" xmlns:epub="http://www.idpf.org/2007/ops">
        <head><title>目录</title></head><body><nav epub:type="toc"><ol>\(navLinks.joined())</ol></nav></body></html>
        """
        entries.append(("OEBPS/nav.xhtml", Data(navHTML.utf8)))

        let dirAttr = isVert ? #" page-progression-direction="rtl""# : ""
        let authorXML = safeAuthor.isEmpty ? "" : "<dc:creator>\(safeAuthor)</dc:creator>"
        let opf = """
        <?xml version="1.0" encoding="utf-8"?>
        <package xmlns="http://www.idpf.org/2007/opf" version="3.0" unique-identifier="uid">
        <metadata xmlns:dc="http://purl.org/dc/elements/1.1/">
        <dc:identifier id="uid">urn:hakoniwa:local-txt:\(raw.count)</dc:identifier>
        <dc:title>\(safeTitle)</dc:title>\(authorXML)
        <dc:language>\(xmlEscape(lang))</dc:language>
        </metadata>
        <manifest>\(manifestItems.joined())</manifest>
        <spine\(dirAttr)>\(spineItems.joined())</spine>
        </package>
        """
        entries.append(("OEBPS/content.opf", Data(opf.utf8)))
        return packStoredZip(entries: entries)
    }

    private static func xmlEscape(_ s: String) -> String {
        s.replacingOccurrences(of: "&", with: "&amp;")
            .replacingOccurrences(of: "<", with: "&lt;")
            .replacingOccurrences(of: ">", with: "&gt;")
            .replacingOccurrences(of: "\"", with: "&quot;")
    }

    private static let crc32Table: [UInt32] = {
        (0..<256).map { i -> UInt32 in
            var c = UInt32(i)
            for _ in 0..<8 {
                c = (c & 1) != 0 ? (0xEDB88320 ^ (c >> 1)) : (c >> 1)
            }
            return c
        }
    }()

    private static func crc32(_ data: Data) -> UInt32 {
        var crc: UInt32 = 0xFFFFFFFF
        for byte in data {
            let idx = Int((crc ^ UInt32(byte)) & 0xFF)
            crc = crc32Table[idx] ^ (crc >> 8)
        }
        return crc ^ 0xFFFFFFFF
    }

    private static func appendLE(_ out: inout Data, _ v: UInt16) {
        out.append(UInt8(v & 0xFF))
        out.append(UInt8((v >> 8) & 0xFF))
    }

    private static func appendLE(_ out: inout Data, _ v: UInt32) {
        out.append(UInt8(v & 0xFF))
        out.append(UInt8((v >> 8) & 0xFF))
        out.append(UInt8((v >> 16) & 0xFF))
        out.append(UInt8((v >> 24) & 0xFF))
    }

    private static func packStoredZip(entries: [(name: String, data: Data)]) -> Data {
        var out = Data()
        var central = Data()
        for entry in entries {
            let nameData = Data(entry.name.utf8)
            let checksum = crc32(entry.data)
            let size = UInt32(entry.data.count)
            let localOffset = UInt32(out.count)

            // Local file header
            appendLE(&out, UInt32(0x04034B50))
            appendLE(&out, UInt16(20)) // version needed
            appendLE(&out, UInt16(0x0800)) // UTF-8 filename flag
            appendLE(&out, UInt16(0)) // method: STORED
            appendLE(&out, UInt16(0)) // mod time
            appendLE(&out, UInt16(0)) // mod date
            appendLE(&out, checksum)
            appendLE(&out, size)
            appendLE(&out, size)
            appendLE(&out, UInt16(nameData.count))
            appendLE(&out, UInt16(0)) // extra len
            out.append(nameData)
            out.append(entry.data)

            // Central directory entry
            appendLE(&central, UInt32(0x02014B50))
            appendLE(&central, UInt16(20)) // version made by
            appendLE(&central, UInt16(20)) // version needed
            appendLE(&central, UInt16(0x0800)) // UTF-8 flag
            appendLE(&central, UInt16(0)) // method: STORED
            appendLE(&central, UInt16(0)) // mod time
            appendLE(&central, UInt16(0)) // mod date
            appendLE(&central, checksum)
            appendLE(&central, size)
            appendLE(&central, size)
            appendLE(&central, UInt16(nameData.count))
            appendLE(&central, UInt16(0)) // extra len
            appendLE(&central, UInt16(0)) // comment len
            appendLE(&central, UInt16(0)) // disk start
            appendLE(&central, UInt16(0)) // internal attrs
            appendLE(&central, UInt32(0)) // external attrs
            appendLE(&central, localOffset)
            central.append(nameData)
        }
        let cdOffset = UInt32(out.count)
        let cdSize = UInt32(central.count)
        out.append(central)

        // End of central directory
        appendLE(&out, UInt32(0x06054B50))
        appendLE(&out, UInt16(0))
        appendLE(&out, UInt16(0))
        appendLE(&out, UInt16(entries.count))
        appendLE(&out, UInt16(entries.count))
        appendLE(&out, cdSize)
        appendLE(&out, cdOffset)
        appendLE(&out, UInt16(0))
        return out
    }
}
