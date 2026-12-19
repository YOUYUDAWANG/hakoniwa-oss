import Compression
import Foundation
import Network

// MARK: - 完整离线写队列（划线 / 书签 / 认知反馈 / 元数据 / 离线导入）

enum BookOutboxOp: Codable, Equatable, Identifiable {
    case addHighlight(opId: String, localId: Int, bookId: Int, cfi: String, quote: String, chapterTitle: String, color: String)
    case updateHighlight(opId: String, bookId: Int, highlightId: Int, note: String?, color: String?)
    case deleteHighlight(opId: String, bookId: Int, highlightId: Int)
    case addBookmark(opId: String, localId: Int, bookId: Int, cfi: String, fraction: Double, chapter: String, excerpt: String)
    case deleteBookmark(opId: String, bookId: Int, bookmarkId: Int)
    case cognitionFeedback(opId: String, bookId: Int, chapter: Int, payload: [String: String])
    case updateMetadata(opId: String, bookId: Int, title: String?, authors: String?, readingStatus: String?, shelfTags: [String]?)
    case importLocalBook(opId: String, localBookId: Int, localPath: String, filename: String)

    func replacingBook(_ local: Int, with server: Int) -> Self {
        switch self {
        case let .addHighlight(op, id, b, cfi, quote, title, color) where b == local:
            return .addHighlight(opId: op, localId: id, bookId: server, cfi: cfi, quote: quote, chapterTitle: title, color: color)
        case let .updateHighlight(op, b, id, note, color) where b == local:
            return .updateHighlight(opId: op, bookId: server, highlightId: id, note: note, color: color)
        case let .deleteHighlight(op, b, id) where b == local:
            return .deleteHighlight(opId: op, bookId: server, highlightId: id)
        case let .addBookmark(op, id, b, cfi, fraction, chapter, excerpt) where b == local:
            return .addBookmark(opId: op, localId: id, bookId: server, cfi: cfi, fraction: fraction, chapter: chapter, excerpt: excerpt)
        case let .deleteBookmark(op, b, id) where b == local:
            return .deleteBookmark(opId: op, bookId: server, bookmarkId: id)
        case let .cognitionFeedback(op, b, chapter, payload) where b == local:
            return .cognitionFeedback(opId: op, bookId: server, chapter: chapter, payload: payload)
        case let .updateMetadata(op, b, title, authors, status, tags) where b == local:
            return .updateMetadata(opId: op, bookId: server, title: title, authors: authors, readingStatus: status, shelfTags: tags)
        default: return self
        }
    }

    var id: String {
        switch self {
        case let .addHighlight(id, _, _, _, _, _, _),
             let .updateHighlight(id, _, _, _, _),
             let .deleteHighlight(id, _, _),
             let .addBookmark(id, _, _, _, _, _, _),
             let .deleteBookmark(id, _, _),
             let .cognitionFeedback(id, _, _, _),
             let .updateMetadata(id, _, _, _, _, _),
             let .importLocalBook(id, _, _, _):
            return id
        }
    }
}

final class BookOutboxStore: @unchecked Sendable {
    static let shared = BookOutboxStore()

    let url: URL
    private let fm: FileManager
    private let lock = NSLock()

    init(url: URL? = nil, fileManager: FileManager = .default) {
        self.fm = fileManager
        let support = fileManager.urls(for: .applicationSupportDirectory, in: .userDomainMask).first ?? fileManager.temporaryDirectory
        self.url = url ?? support.appendingPathComponent("HakoniwaBooksOutbox.json")
    }

    func all() -> [BookOutboxOp] {
        lock.lock(); defer { lock.unlock() }
        return readLocked()
    }

    var count: Int { all().count }

    func enqueue(_ op: BookOutboxOp) {
        lock.lock(); defer { lock.unlock() }
        var ops = readLocked()
        switch op {
        case let .deleteHighlight(_, bookId, hid) where hid < 0:
            // 删除尚未同步的本地临时划线：直接抵消之前的 add/update
            ops.removeAll { item in
                switch item {
                case let .addHighlight(_, lid, bid, _, _, _, _) where bid == bookId && lid == hid: return true
                case let .updateHighlight(_, bid, id, _, _) where bid == bookId && id == hid: return true
                default: return false
                }
            }
            writeLocked(ops)
            return
        case let .deleteBookmark(_, bookId, bid) where bid < 0:
            ops.removeAll { item in
                if case let .addBookmark(_, lid, bkid, _, _, _, _) = item, bkid == bookId, lid == bid { return true }
                return false
            }
            writeLocked(ops)
            return
        default:
            ops.append(op)
            writeLocked(ops)
        }
    }

    func finishImport(opId: String, localId: Int, serverId: Int) {
        lock.lock(); defer { lock.unlock() }
        let rest = readLocked().filter { $0.id != opId }
        writeLocked(rest.map { $0.replacingBook(localId, with: serverId) })
    }

    func remove(opId: String) {
        lock.lock(); defer { lock.unlock() }
        var ops = readLocked()
        ops.removeAll { $0.id == opId }
        writeLocked(ops)
    }

    /// 删除整本书（含仅本机导入的临时书）时清掉所有关联它的待同步写入，防止孤儿操作残留。
    func removeAll(forBookId bookId: Int) {
        lock.lock(); defer { lock.unlock() }
        var ops = readLocked()
        ops.removeAll { item in
            switch item {
            case let .addHighlight(_, _, bid, _, _, _, _),
                 let .updateHighlight(_, bid, _, _, _),
                 let .deleteHighlight(_, bid, _),
                 let .addBookmark(_, _, bid, _, _, _, _),
                 let .deleteBookmark(_, bid, _),
                 let .cognitionFeedback(_, bid, _, _),
                 let .updateMetadata(_, bid, _, _, _, _),
                 let .importLocalBook(_, bid, _, _):
                return bid == bookId
            }
        }
        writeLocked(ops)
    }

    /// 离线新建的划线/书签同步成功后，把队列里后续引用它的临时负 ID 全部改写为真实服务端 ID。
    func remapHighlightID(bookId: Int, localId: Int, serverId: Int) {
        lock.lock(); defer { lock.unlock() }
        var ops = readLocked()
        for i in ops.indices {
            switch ops[i] {
            case let .updateHighlight(opId, bid, hid, note, color) where bid == bookId && hid == localId:
                ops[i] = .updateHighlight(opId: opId, bookId: bid, highlightId: serverId, note: note, color: color)
            case let .deleteHighlight(opId, bid, hid) where bid == bookId && hid == localId:
                ops[i] = .deleteHighlight(opId: opId, bookId: bid, highlightId: serverId)
            default:
                break
            }
        }
        writeLocked(ops)
    }

    func remapBookmarkID(bookId: Int, localId: Int, serverId: Int) {
        lock.lock(); defer { lock.unlock() }
        var ops = readLocked()
        for i in ops.indices {
            if case let .deleteBookmark(opId, bid, bmid) = ops[i], bid == bookId, bmid == localId {
                ops[i] = .deleteBookmark(opId: opId, bookId: bid, bookmarkId: serverId)
            }
        }
        writeLocked(ops)
    }

    private func readLocked() -> [BookOutboxOp] {
        guard let data = try? Data(contentsOf: url),
              let list = try? JSONDecoder().decode([BookOutboxOp].self, from: data) else { return [] }
        return list
    }

    private func writeLocked(_ ops: [BookOutboxOp]) {
        let dir = url.deletingLastPathComponent()
        if !fm.fileExists(atPath: dir.path) {
            try? fm.createDirectory(at: dir, withIntermediateDirectories: true)
        }
        if ops.isEmpty {
            try? fm.removeItem(at: url)
            return
        }
        if let data = try? JSONEncoder().encode(ops) {
            try? data.write(to: url, options: .atomic)
        }
    }
}

// MARK: - 网络恢复自动同步（NWPathMonitor）

final class BookNetworkMonitor {
    static let shared = BookNetworkMonitor()

    private let monitor = NWPathMonitor()
    private let queue = DispatchQueue(label: "org.hakoniwa.shuxi.books.net", qos: .utility)
    private var started = false
    private var lastSatisfied: Bool?
    private let lock = NSLock()
    private var callbacks: [UUID: @MainActor () -> Void] = [:]

    var onReconnect: (@MainActor () -> Void)? {
        didSet {
            lock.lock()
            callbacks[Self.defaultKey] = onReconnect
            lock.unlock()
        }
    }

    private static let defaultKey = UUID()

    private(set) var isOnline = true

    /// 联网那一刻要跑的补传回调数；后注册的不会顶掉先注册的。
    func registeredReconnectCount() -> Int {
        lock.lock(); defer { lock.unlock() }
        return callbacks.count
    }

    func start(onReconnect: @escaping @MainActor () -> Void) {
        start(onReconnect: onReconnect, key: Self.defaultKey)
    }

    func start(onReconnect: @escaping @MainActor () -> Void, key: UUID) {
        lock.lock()
        callbacks[key] = onReconnect
        let first = !started
        started = true
        lock.unlock()
        guard first else { return }
        monitor.pathUpdateHandler = { [weak self] path in
            guard let self else { return }
            let nowOnline = (path.status == .satisfied)
            let prev = self.lastSatisfied
            self.lastSatisfied = nowOnline
            self.isOnline = nowOnline
            guard nowOnline, prev == false else { return }
            let handlers = self.reconnectSnapshot()
            guard !handlers.isEmpty else { return }
            Task { @MainActor in
                for handler in handlers { handler() }
            }
        }
        monitor.start(queue: queue)
    }

    /// 断网→联网那一刻取一次回调快照：锁保证并发注册不会读到撕裂的字典。
    private func reconnectSnapshot() -> [@MainActor () -> Void] {
        lock.lock(); defer { lock.unlock() }
        return Array(callbacks.values)
    }
}

// MARK: - 自定义字体管理（Documents/HakoniwaBooks/Fonts/）

struct BookCustomFont: Identifiable, Hashable {
    var fileName: String
    var displayName: String
    var url: URL
    var id: String { fileName }
}

final class BookCustomFontStore: @unchecked Sendable {
    static let shared = BookCustomFontStore()
    static let supportedExts: Set<String> = ["ttf", "otf", "woff2", "woff"]

    private static let activeLock = NSLock()
    private static var _active: BookCustomFontStore?

    /// 当前活跃的自定义字体仓库：默认兼容 `.shared`，macOS 按账号切换作用域时自动指向该账号目录。
    static var active: BookCustomFontStore {
        activeLock.lock()
        defer { activeLock.unlock() }
        return _active ?? shared
    }

    static func setActive(_ store: BookCustomFontStore?) {
        activeLock.lock()
        _active = store
        activeLock.unlock()
    }

    static func forAccount(scope: String, fileManager: FileManager = .default) -> BookCustomFontStore {
        ShuxiAccountStorage.makeCustomFontStore(scope: scope, fileManager: fileManager)
    }

    let fontsDir: URL
    private let fm: FileManager

    init(root: URL? = nil, fileManager: FileManager = .default) {
        self.fm = fileManager
        let base = root ?? BookLocalStore.shared.root
        self.fontsDir = base.appendingPathComponent("Fonts", isDirectory: true)
    }

    func ensureDir() {
        if !fm.fileExists(atPath: fontsDir.path) {
            try? fm.createDirectory(at: fontsDir, withIntermediateDirectories: true)
            BookLocalStore.excludeFromBackup(fontsDir)
        }
    }

    func list() -> [BookCustomFont] {
        guard let items = try? fm.contentsOfDirectory(at: fontsDir, includingPropertiesForKeys: nil) else { return [] }
        return items
            .filter { Self.supportedExts.contains($0.pathExtension.lowercased()) }
            .sorted { $0.lastPathComponent.localizedCaseInsensitiveCompare($1.lastPathComponent) == .orderedAscending }
            .map { url in
                BookCustomFont(
                    fileName: url.lastPathComponent,
                    displayName: url.deletingPathExtension().lastPathComponent,
                    url: url
                )
            }
    }

    func fontURL(named fileName: String) -> URL? {
        let clean = (fileName as NSString).lastPathComponent
        guard !clean.isEmpty, clean == fileName, !clean.contains("..") else { return nil }
        let url = fontsDir.appendingPathComponent(clean)
        return fm.fileExists(atPath: url.path) ? url : nil
    }

    @discardableResult
    func importFont(from source: URL) throws -> BookCustomFont {
        let ext = source.pathExtension.lowercased()
        guard Self.supportedExts.contains(ext) else {
            throw NSError(domain: "BookCustomFontStore", code: 1, userInfo: [NSLocalizedDescriptionKey: "只支持 TTF / OTF / WOFF2 字体文件"])
        }
        ensureDir()
        let rawName = source.lastPathComponent
            .replacingOccurrences(of: "/", with: "_")
            .replacingOccurrences(of: "..", with: "_")
        let dest = fontsDir.appendingPathComponent(rawName)
        let accessed = source.startAccessingSecurityScopedResource()
        defer { if accessed { source.stopAccessingSecurityScopedResource() } }
        let data = try Data(contentsOf: source)
        guard data.count >= 64, data.count <= 40 * 1024 * 1024 else {
            throw NSError(domain: "BookCustomFontStore", code: 2, userInfo: [NSLocalizedDescriptionKey: "字体文件无效或超过 40 MB"])
        }
        try data.write(to: dest, options: .atomic)
        BookLocalStore.excludeFromBackup(dest)
        return BookCustomFont(fileName: rawName, displayName: dest.deletingPathExtension().lastPathComponent, url: dest)
    }

    @discardableResult
    func deleteFont(named fileName: String) -> Bool {
        guard let url = fontURL(named: fileName) else { return false }
        do {
            try fm.removeItem(at: url)
            return true
        } catch {
            return false
        }
    }
}

// MARK: - 原生按需流式 EPUB/ZIP 读取器（只读中央目录，不把整本书加载进 JS 内存）

final class BookEpubStreamArchive: @unchecked Sendable {
    struct Entry: Sendable {
        let name: String
        let method: UInt16
        let compressedSize: UInt64
        let uncompressedSize: UInt64
        let localHeaderOffset: UInt64
    }

    let fileURL: URL
    let entries: [String: Entry]
    let entryList: [String]
    private let mtime: TimeInterval

    private static let cacheLock = NSLock()
    private static var cache: [String: BookEpubStreamArchive] = [:]

    static func open(fileURL: URL) -> BookEpubStreamArchive? {
        let key = fileURL.standardizedFileURL.path
        let mtime = ((try? FileManager.default.attributesOfItem(atPath: key)[.modificationDate] as? Date)?.timeIntervalSince1970) ?? 0
        cacheLock.lock()
        if let hit = cache[key], hit.mtime == mtime {
            cacheLock.unlock()
            return hit
        }
        cacheLock.unlock()

        guard let parsed = try? BookEpubStreamArchive(fileURL: fileURL, mtime: mtime) else { return nil }
        cacheLock.lock()
        if cache.count >= 6 { cache.removeAll() }
        cache[key] = parsed
        cacheLock.unlock()
        return parsed
    }

    init(fileURL: URL, mtime: TimeInterval = 0) throws {
        self.fileURL = fileURL
        self.mtime = mtime
        let fh = try FileHandle(forReadingFrom: fileURL)
        defer { try? fh.close() }
        let fileSize = try fh.seekToEnd()
        guard fileSize >= 22 else { throw BookLocalError.badSignature("epub") }

        let tailLen = min(fileSize, 65557)
        try fh.seek(toOffset: fileSize - tailLen)
        let tail = try fh.readToEnd() ?? Data()
        let bytes = [UInt8](tail)

        // 从尾部向前寻找 EOCD 签名 0x06054b50
        var eocdPos: Int?
        var i = bytes.count - 22
        while i >= 0 {
            if bytes[i] == 0x50 && bytes[i + 1] == 0x4B && bytes[i + 2] == 0x05 && bytes[i + 3] == 0x06 {
                eocdPos = i
                break
            }
            i -= 1
        }
        guard let eocd = eocdPos else { throw BookLocalError.badSignature("epub") }

        let cdCount = Int(Self.u16(bytes, eocd + 10))
        let cdSize = UInt64(Self.u32(bytes, eocd + 12))
        let cdOffset = UInt64(Self.u32(bytes, eocd + 16))
        // ZIP64 哨兵时返回失败，让上层平滑回退到常规整包打开
        guard cdCount != 0xFFFF, cdSize != 0xFFFFFFFF, cdOffset != 0xFFFFFFFF,
              cdOffset + cdSize <= fileSize else {
            throw BookLocalError.badSignature("epub")
        }

        try fh.seek(toOffset: cdOffset)
        guard let cdData = try fh.read(upToCount: Int(cdSize)), cdData.count == Int(cdSize) else {
            throw BookLocalError.badSignature("epub")
        }
        let cd = [UInt8](cdData)
        var cursor = 0
        var map: [String: Entry] = [:]
        var names: [String] = []
        names.reserveCapacity(cdCount)

        while cursor + 46 <= cd.count {
            guard cd[cursor] == 0x50 && cd[cursor + 1] == 0x4B && cd[cursor + 2] == 0x01 && cd[cursor + 3] == 0x02 else { break }
            let method = Self.u16(cd, cursor + 10)
            let compSize = UInt64(Self.u32(cd, cursor + 20))
            let uncompSize = UInt64(Self.u32(cd, cursor + 24))
            let nameLen = Int(Self.u16(cd, cursor + 28))
            let extraLen = Int(Self.u16(cd, cursor + 30))
            let commentLen = Int(Self.u16(cd, cursor + 32))
            let localOff = UInt64(Self.u32(cd, cursor + 42))
            let next = cursor + 46 + nameLen + extraLen + commentLen
            guard next <= cd.count else { break }

            let nameSlice = cd[(cursor + 46)..<(cursor + 46 + nameLen)]
            if let name = String(bytes: nameSlice, encoding: .utf8) ?? String(bytes: nameSlice, encoding: .isoLatin1) {
                let clean = name.hasPrefix("/") ? String(name.dropFirst()) : name
                map[clean] = Entry(
                    name: clean,
                    method: method,
                    compressedSize: compSize,
                    uncompressedSize: uncompSize,
                    localHeaderOffset: localOff
                )
                names.append(clean)
            }
            cursor = next
        }
        guard !map.isEmpty else { throw BookLocalError.badSignature("epub") }
        self.entries = map
        self.entryList = names
    }

    func readEntry(named rawName: String) -> Data? {
        let name = rawName.hasPrefix("/") ? String(rawName.dropFirst()) : rawName
        guard let entry = entries[name] ?? entries[name.removingPercentEncoding ?? name] else { return nil }
        guard let fh = try? FileHandle(forReadingFrom: fileURL) else { return nil }
        defer { try? fh.close() }

        do {
            try fh.seek(toOffset: entry.localHeaderOffset)
            guard let hdr = try fh.read(upToCount: 30), hdr.count == 30 else { return nil }
            let hb = [UInt8](hdr)
            guard hb[0] == 0x50 && hb[1] == 0x4B && hb[2] == 0x03 && hb[3] == 0x04 else { return nil }
            let nameLen = UInt64(Self.u16(hb, 26))
            let extraLen = UInt64(Self.u16(hb, 28))
            try fh.seek(toOffset: entry.localHeaderOffset + 30 + nameLen + extraLen)
            if entry.compressedSize == 0 { return Data() }
            guard let payload = try fh.read(upToCount: Int(entry.compressedSize)) else { return nil }

            if entry.method == 0 {
                return payload
            }
            if entry.method == 8 {
                return Self.inflateRawDeflate(payload, expectedSize: Int(entry.uncompressedSize))
            }
            return nil
        } catch {
            return nil
        }
    }

    func sizeOfEntry(named rawName: String) -> Int? {
        let name = rawName.hasPrefix("/") ? String(rawName.dropFirst()) : rawName
        guard let entry = entries[name] ?? entries[name.removingPercentEncoding ?? name] else { return nil }
        return Int(entry.uncompressedSize)
    }

    static func inflateRawDeflate(_ data: Data, expectedSize: Int) -> Data? {
        let dstCap = max(expectedSize + 64, 4096)
        if expectedSize > 0 && expectedSize <= 32 * 1024 * 1024 {
            var out = Data(count: dstCap)
            let decoded: Int = out.withUnsafeMutableBytes { dstPtr in
                data.withUnsafeBytes { srcPtr in
                    guard let dstBase = dstPtr.bindMemory(to: UInt8.self).baseAddress,
                          let srcBase = srcPtr.bindMemory(to: UInt8.self).baseAddress else { return 0 }
                    return compression_decode_buffer(
                        dstBase, dstCap,
                        srcBase, data.count,
                        nil,
                        COMPRESSION_ZLIB
                    )
                }
            }
            if decoded > 0 && (decoded == expectedSize || decoded < dstCap) {
                out.count = decoded
                return out
            }
        }
        // 流式兜底（未知解压后尺寸或超大单条资源）
        var stream = compression_stream(dst_ptr: UnsafeMutablePointer<UInt8>(bitPattern: 1)!, dst_size: 0, src_ptr: UnsafePointer<UInt8>(bitPattern: 1)!, src_size: 0, state: nil)
        guard compression_stream_init(&stream, COMPRESSION_STREAM_DECODE, COMPRESSION_ZLIB) == COMPRESSION_STATUS_OK else { return nil }
        defer { compression_stream_destroy(&stream) }
        var result = Data()
        let chunkSize = 65536
        let dstBuf = UnsafeMutablePointer<UInt8>.allocate(capacity: chunkSize)
        defer { dstBuf.deallocate() }
        return data.withUnsafeBytes { srcRaw -> Data? in
            guard let srcBase = srcRaw.bindMemory(to: UInt8.self).baseAddress else { return nil }
            stream.src_ptr = srcBase
            stream.src_size = data.count
            while true {
                stream.dst_ptr = dstBuf
                stream.dst_size = chunkSize
                let status = compression_stream_process(&stream, Int32(COMPRESSION_STREAM_FINALIZE.rawValue))
                let produced = chunkSize - stream.dst_size
                if produced > 0 { result.append(dstBuf, count: produced) }
                if status == COMPRESSION_STATUS_END { return result }
                if status == COMPRESSION_STATUS_ERROR { return nil }
                if produced == 0 && stream.src_size == 0 { return result }
            }
        }
    }

    private static func u16(_ b: [UInt8], _ o: Int) -> UInt16 {
        UInt16(b[o]) | (UInt16(b[o + 1]) << 8)
    }

    private static func u32(_ b: [UInt8], _ o: Int) -> UInt32 {
        UInt32(b[o]) | (UInt32(b[o + 1]) << 8) | (UInt32(b[o + 2]) << 16) | (UInt32(b[o + 3]) << 24)
    }

    // MARK: - 离线锁屏跨章听书：按 spine 序号直接提取章节句子、原书振假名读音与真实目录

    struct EpubTOCItem: Identifiable, Equatable, Sendable {
        var id: Int { chapterIndex }
        let chapterIndex: Int
        let title: String
    }

    private struct ManifestItem {
        let id: String
        let href: String
        let attrs: String
    }

    private func parseOPFPackage() -> (opfDir: String, items: [ManifestItem], spinePaths: [String])? {
        guard let containerData = readEntry(named: "META-INF/container.xml"),
              let containerXML = String(data: containerData, encoding: .utf8),
              let opfPath = Self.firstCapture(in: containerXML, pattern: #"full-path\s*=\s*["']([^"']+)["']"#),
              let opfData = readEntry(named: opfPath),
              let opfXML = String(data: opfData, encoding: .utf8) else { return nil }

        let opfDir: String = {
            if let slash = opfPath.lastIndex(of: "/") { return String(opfPath[...slash]) }
            return ""
        }()

        var items: [ManifestItem] = []
        var byId: [String: String] = [:]
        if let itemRx = try? NSRegularExpression(pattern: #"<item\b([^>]+)/?>"#, options: [.caseInsensitive, .dotMatchesLineSeparators]) {
            let ns = opfXML as NSString
            for m in itemRx.matches(in: opfXML, range: NSRange(location: 0, length: ns.length)) {
                let attrs = ns.substring(with: m.range(at: 1))
                if let id = Self.firstCapture(in: attrs, pattern: #"\bid\s*=\s*["']([^"']+)["']"#),
                   let href = Self.firstCapture(in: attrs, pattern: #"\bhref\s*=\s*["']([^"']+)["']"#) {
                    let clean = href.removingPercentEncoding ?? href
                    items.append(ManifestItem(id: id, href: clean, attrs: attrs))
                    byId[id] = clean
                }
            }
        }

        var spinePaths: [String] = []
        if let refRx = try? NSRegularExpression(pattern: #"<itemref\b[^>]*\bidref\s*=\s*["']([^"']+)["']"#, options: [.caseInsensitive]) {
            let ns = opfXML as NSString
            for m in refRx.matches(in: opfXML, range: NSRange(location: 0, length: ns.length)) {
                let idref = ns.substring(with: m.range(at: 1))
                if let href = byId[idref] {
                    let noFrag = href.components(separatedBy: "#").first ?? href
                    spinePaths.append(Self.normalizeZipPath(opfDir + noFrag))
                }
            }
        }
        return (opfDir, items, spinePaths)
    }

    func extractTOCEntries() -> [EpubTOCItem] {
        guard let pkg = parseOPFPackage(), !pkg.spinePaths.isEmpty else { return [] }
        var pathToSpine: [String: Int] = [:]
        for (idx, path) in pkg.spinePaths.enumerated() {
            pathToSpine[path.lowercased()] = idx
        }

        var out: [EpubTOCItem] = []
        var seenSpine: Set<Int> = []
        func appendIfNew(rawHref: String, baseDir: String, rawLabel: String) {
            let cleanLabel = Self.cleanWhitespace(Self.decodeEntities(Self.stripTags(rawLabel)))
            guard !cleanLabel.isEmpty else { return }
            let rawNoFrag = (rawHref.removingPercentEncoding ?? rawHref).components(separatedBy: "#").first ?? ""
            guard !rawNoFrag.isEmpty else { return }
            let resolved = Self.normalizeZipPath(baseDir + rawNoFrag).lowercased()
            if let spineIdx = pathToSpine[resolved], seenSpine.insert(spineIdx).inserted {
                out.append(EpubTOCItem(chapterIndex: spineIdx, title: cleanLabel))
            }
        }

        if let navItem = pkg.items.first(where: { $0.attrs.range(of: #"\bproperties\s*=\s*["'][^"']*\bnav\b"#, options: [.regularExpression, .caseInsensitive]) != nil }) {
            let navPath = Self.normalizeZipPath(pkg.opfDir + (navItem.href.components(separatedBy: "#").first ?? navItem.href))
            let navDir = navPath.lastIndex(of: "/").map { String(navPath[...$0]) } ?? ""
            if let data = readEntry(named: navPath), let html = String(data: data, encoding: .utf8) {
                let scope = Self.firstCapture(in: html, pattern: #"<nav\b[^>]*epub:type\s*=\s*["'][^"']*\btoc\b[^"']*["'][^>]*>(.*?)</nav>"#)
                    ?? Self.firstCapture(in: html, pattern: #"<nav\b[^>]*>(.*?)</nav>"#)
                    ?? html
                if let linkRx = try? NSRegularExpression(pattern: #"<a\b[^>]*\bhref\s*=\s*["']([^"']+)["'][^>]*>(.*?)</a>"#, options: [.caseInsensitive, .dotMatchesLineSeparators]) {
                    let ns = scope as NSString
                    for m in linkRx.matches(in: scope, range: NSRange(location: 0, length: ns.length)) {
                        appendIfNew(rawHref: ns.substring(with: m.range(at: 1)), baseDir: navDir, rawLabel: ns.substring(with: m.range(at: 2)))
                    }
                }
            }
        }

        if out.isEmpty,
           let ncxItem = pkg.items.first(where: { $0.attrs.localizedCaseInsensitiveContains("x-dtbncx") || $0.href.lowercased().hasSuffix(".ncx") }) {
            let ncxPath = Self.normalizeZipPath(pkg.opfDir + ncxItem.href)
            let ncxDir = ncxPath.lastIndex(of: "/").map { String(ncxPath[...$0]) } ?? ""
            if let data = readEntry(named: ncxPath), let xml = String(data: data, encoding: .utf8),
               let ptRx = try? NSRegularExpression(pattern: #"<navLabel\b[^>]*>.*?<text\b[^>]*>(.*?)</text>.*?</navLabel>\s*<content\b[^>]*\bsrc\s*=\s*["']([^"']+)["']"#, options: [.caseInsensitive, .dotMatchesLineSeparators]) {
                let ns = xml as NSString
                for m in ptRx.matches(in: xml, range: NSRange(location: 0, length: ns.length)) {
                    appendIfNew(rawHref: ns.substring(with: m.range(at: 2)), baseDir: ncxDir, rawLabel: ns.substring(with: m.range(at: 1)))
                }
            }
        }
        return out
    }

    func chapterTitle(forSpineIndex index: Int) -> String? {
        let toc = extractTOCEntries()
        if let exact = toc.first(where: { $0.chapterIndex == index }), !exact.title.isEmpty {
            return exact.title
        }
        let placeholders: Set<String> = ["表紙", "目次", "本編", "カバー", "口絵", "Cover", "Table of Contents"]
        if let nearest = toc.filter({ $0.chapterIndex <= index }).max(by: { $0.chapterIndex < $1.chapterIndex }) {
            let clean = nearest.title.trimmingCharacters(in: .whitespacesAndNewlines)
            if !clean.isEmpty, !placeholders.contains(clean) {
                return clean
            }
        }
        return nil
    }

    func extractChapterSentences(chapterIndex: Int) -> (title: String, sentences: [ReaderTTSSentence], totalChapters: Int)? {
        guard chapterIndex >= 0,
              let pkg = parseOPFPackage(),
              chapterIndex < pkg.spinePaths.count else { return nil }
        let resolvedPath = pkg.spinePaths[chapterIndex]
        let spineHrefs = pkg.spinePaths
        guard let htmlData = readEntry(named: resolvedPath),
              let html = String(data: htmlData, encoding: .utf8) ?? String(data: htmlData, encoding: .isoLatin1) else {
            return nil
        }

        let title = Self.decodeEntities(
            Self.stripTags(
                Self.firstCapture(in: html, pattern: #"<h[1-3][^>]*>(.*?)</h[1-3]>"#)
                ?? Self.firstCapture(in: html, pattern: #"<title[^>]*>(.*?)</title>"#)
                ?? ""
            )
        ).trimmingCharacters(in: .whitespacesAndNewlines)

        let body = Self.firstCapture(in: html, pattern: #"<body[^>]*>(.*)</body>"#) ?? html
        let cleanedBody = body
            .replacingOccurrences(of: #"<(script|style|nav)\b[^>]*>.*?</\1>"#, with: "", options: [.regularExpression, .caseInsensitive])

        var blocks: [String] = []
        if let blkRx = try? NSRegularExpression(pattern: #"<(p|h[1-6]|li|blockquote)\b[^>]*>(.*?)</\1>"#, options: [.caseInsensitive, .dotMatchesLineSeparators]) {
            let ns = cleanedBody as NSString
            for m in blkRx.matches(in: cleanedBody, range: NSRange(location: 0, length: ns.length)) {
                blocks.append(ns.substring(with: m.range(at: 2)))
            }
        }
        if blocks.isEmpty {
            blocks = cleanedBody.components(separatedBy: "\n").filter { !$0.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty }
        }

        var out: [ReaderTTSSentence] = []
        var nextId = 0
        for (pIdx, rawBlock) in blocks.enumerated() {
            let display = Self.cleanWhitespace(Self.decodeEntities(Self.stripTags(Self.stripRubyAnnotations(rawBlock))))
            guard !display.isEmpty else { continue }
            let spoken = Self.cleanWhitespace(Self.decodeEntities(Self.stripTags(Self.applyRubyReadings(rawBlock))))
            let dispParts = Self.splitSentencesSimple(display)
            let spkParts = Self.splitSentencesSimple(spoken.isEmpty ? display : spoken)
            let useSpokenPerPart = (dispParts.count == spkParts.count)
            var offset = 0
            for (idx, part) in dispParts.enumerated() {
                let isDlg = part.hasPrefix("「") || part.hasPrefix("『") || part.hasPrefix("“")
                let sp = useSpokenPerPart ? spkParts[idx] : (dispParts.count == 1 ? (spoken.isEmpty ? part : spoken) : part)
                out.append(ReaderTTSSentence(
                    id: nextId,
                    pIdx: pIdx,
                    start: offset,
                    end: offset + part.count,
                    text: part,
                    spokenText: sp,
                    isDialogue: isDlg,
                    visible: false
                ))
                offset += part.count
                nextId += 1
            }
        }
        return (title, out, spineHrefs.count)
    }

    private static func normalizeZipPath(_ raw: String) -> String {
        var parts: [String] = []
        for comp in raw.split(separator: "/") {
            if comp == "." || comp.isEmpty { continue }
            if comp == ".." { if !parts.isEmpty { parts.removeLast() } }
            else { parts.append(String(comp)) }
        }
        return parts.joined(separator: "/")
    }

    private static func firstCapture(in text: String, pattern: String) -> String? {
        guard let rx = try? NSRegularExpression(pattern: pattern, options: [.caseInsensitive, .dotMatchesLineSeparators]) else { return nil }
        let ns = text as NSString
        guard let m = rx.firstMatch(in: text, range: NSRange(location: 0, length: ns.length)), m.numberOfRanges > 1 else { return nil }
        return ns.substring(with: m.range(at: 1))
    }

    private static func stripRubyAnnotations(_ html: String) -> String {
        html.replacingOccurrences(of: #"<(rt|rp)\b[^>]*>.*?</\1>"#, with: "", options: [.regularExpression, .caseInsensitive])
    }

    private static func applyRubyReadings(_ html: String) -> String {
        guard let rx = try? NSRegularExpression(pattern: #"<ruby\b[^>]*>(.*?)</ruby>"#, options: [.caseInsensitive, .dotMatchesLineSeparators]) else { return html }
        let ns = html as NSString
        var result = ""
        var last = 0
        for m in rx.matches(in: html, range: NSRange(location: 0, length: ns.length)) {
            result += ns.substring(with: NSRange(location: last, length: m.range.location - last))
            let inner = ns.substring(with: m.range(at: 1))
            var readings: [String] = []
            if let rtRx = try? NSRegularExpression(pattern: #"<rt\b[^>]*>(.*?)</rt>"#, options: [.caseInsensitive, .dotMatchesLineSeparators]) {
                let ins = inner as NSString
                for rm in rtRx.matches(in: inner, range: NSRange(location: 0, length: ins.length)) {
                    let rt = stripTags(ins.substring(with: rm.range(at: 1))).trimmingCharacters(in: .whitespacesAndNewlines)
                    if !rt.isEmpty, rt.unicodeScalars.contains(where: { (0x3040...0x30FF).contains($0.value) }) {
                        readings.append(rt)
                    }
                }
            }
            result += readings.isEmpty ? stripRubyAnnotations(inner) : readings.joined()
            last = m.range.location + m.range.length
        }
        result += ns.substring(from: last)
        return result
    }

    private static func stripTags(_ html: String) -> String {
        html.replacingOccurrences(of: #"<[^>]+>"#, with: "", options: .regularExpression)
    }

    private static func decodeEntities(_ s: String) -> String {
        s.replacingOccurrences(of: "&nbsp;", with: " ")
            .replacingOccurrences(of: "&amp;", with: "&")
            .replacingOccurrences(of: "&lt;", with: "<")
            .replacingOccurrences(of: "&gt;", with: ">")
            .replacingOccurrences(of: "&quot;", with: "\"")
            .replacingOccurrences(of: "&#39;", with: "'")
    }

    private static func cleanWhitespace(_ s: String) -> String {
        s.replacingOccurrences(of: #"\s+"#, with: " ", options: .regularExpression).trimmingCharacters(in: .whitespacesAndNewlines)
    }

    private static func splitSentencesSimple(_ text: String) -> [String] {
        var out: [String] = []
        var cur = ""
        let enders: Set<Character> = ["。", "！", "？", "!", "?"]
        let closers: Set<Character> = ["」", "』", "”", ")", "）"]
        let chars = Array(text)
        var i = 0
        while i < chars.count {
            let ch = chars[i]
            cur.append(ch)
            if enders.contains(ch) {
                while i + 1 < chars.count && closers.contains(chars[i + 1]) {
                    i += 1
                    cur.append(chars[i])
                }
                let t = cur.trimmingCharacters(in: .whitespacesAndNewlines)
                if !t.isEmpty { out.append(t) }
                cur = ""
            }
            i += 1
        }
        let rem = cur.trimmingCharacters(in: .whitespacesAndNewlines)
        if !rem.isEmpty { out.append(rem) }
        return out
    }
}
