import Foundation
import WebKit

// MARK: - hakoniwa-book:// 同源离线资源

/// 给阅读器 WKWebView 供文件：
/// - `hakoniwa-book://app/reader-bridge.html`、`books-core.js`、`foliate-js/*` → App 包内同源资源；
/// - `hakoniwa-book://app/book/{id}.{ext}` → 本机永久书库里的书。
final class BookSchemeHandler: NSObject, WKURLSchemeHandler {
    static let scheme = "hakoniwa-book"
    static let host = "app"
    static var bridgeURL: URL { URL(string: "\(scheme)://\(host)/reader-bridge.html")! }
    static func bookURL(bookId: Int, ext: String) -> URL {
        URL(string: "\(scheme)://\(host)/book/\(bookId).\(BookLocalStore.sanitizedExt(ext))")!
    }

    let bundleRoot: URL
    let store: BookLocalStore
    let fontStore: BookCustomFontStore?
    private let taskLock = NSLock()
    private var activeTasks: Set<ObjectIdentifier> = []
    private let ioQueue = DispatchQueue(label: "org.hakoniwa.shuxi.scheme.io", qos: .userInitiated)

    init(bundleRoot: URL? = nil, store: BookLocalStore = .shared, fontStore: BookCustomFontStore? = nil) {
        #if os(macOS)
        self.bundleRoot = bundleRoot ?? (Bundle.main.resourceURL ?? Bundle.main.bundleURL)
        #else
        self.bundleRoot = bundleRoot ?? Bundle.main.bundleURL
        #endif
        self.store = store
        self.fontStore = fontStore
    }

    /// 把请求路径映射成磁盘文件；越界（`..`）、未知路径一律 nil。
    func resolve(path rawPath: String) -> URL? {
        let path = rawPath.removingPercentEncoding ?? rawPath
        let parts = path.split(separator: "/", omittingEmptySubsequences: true).map(String.init)
        guard !parts.isEmpty, !parts.contains(".."), !parts.contains(".") else { return nil }
        if parts == ["reader-bridge.html"] {
            return bundleRoot.appendingPathComponent("reader-bridge.html")
        }
        if parts == ["books-core.js"] {
            return bundleRoot.appendingPathComponent("books-core.js")
        }
        if parts.first == "foliate-js", parts.count >= 2 {
            let base = bundleRoot.appendingPathComponent("foliate-js", isDirectory: true)
            let url = parts.dropFirst().reduce(base) { $0.appendingPathComponent($1) }
            return url.standardizedFileURL.path.hasPrefix(base.standardizedFileURL.path) ? url : nil
        }
        if parts.first == "book", parts.count == 2 {
            let name = parts[1] as NSString
            guard let id = Int(name.deletingPathExtension), id != 0 else { return nil }
            return store.localURL(for: id, ext: name.pathExtension)
        }
        if parts.first == "font", parts.count == 2 {
            let activeFonts = fontStore ?? BookCustomFontStore.active
            return activeFonts.fontURL(named: parts[1])
        }
        return nil
    }

    static func mimeType(forExtension ext: String) -> String {
        switch ext.lowercased() {
        case "html", "htm": return "text/html; charset=utf-8"
        case "xhtml": return "application/xhtml+xml; charset=utf-8"
        case "xml", "opf", "ncx": return "application/xml; charset=utf-8"
        case "js", "mjs": return "text/javascript; charset=utf-8"
        case "css": return "text/css; charset=utf-8"
        case "json": return "application/json"
        case "svg": return "image/svg+xml"
        case "png": return "image/png"
        case "jpg", "jpeg": return "image/jpeg"
        case "gif": return "image/gif"
        case "webp": return "image/webp"
        case "ttf": return "font/ttf"
        case "otf": return "font/otf"
        case "woff": return "font/woff"
        case "woff2": return "font/woff2"
        case "epub": return "application/epub+zip"
        case "mobi", "azw": return "application/x-mobipocket-ebook"
        case "azw3": return "application/vnd.amazon.ebook"
        case "fb2": return "application/x-fictionbook+xml"
        case "fbz": return "application/x-zip-compressed-fb2"
        case "cbz": return "application/vnd.comicbook+zip"
        case "txt": return "text/plain; charset=utf-8"
        default: return "application/octet-stream"
        }
    }

    /// 解析 `Range: bytes=a-b` / `bytes=a-` / `bytes=-n`，返回闭区间；不合法或越界返回 nil。
    static func parseRange(_ header: String?, length: Int) -> ClosedRange<Int>? {
        guard let header, length > 0 else { return nil }
        let h = header.trimmingCharacters(in: .whitespaces).lowercased()
        guard h.hasPrefix("bytes="), !h.contains(",") else { return nil }
        let spec = h.dropFirst("bytes=".count)
        let bits = spec.split(separator: "-", maxSplits: 1, omittingEmptySubsequences: false).map { String($0) }
        guard bits.count == 2 else { return nil }
        if bits[0].isEmpty {
            guard let n = Int(bits[1]), n > 0 else { return nil }
            return max(0, length - n)...(length - 1)
        }
        guard let start = Int(bits[0]), start >= 0, start < length else { return nil }
        let end = bits[1].isEmpty ? length - 1 : min(Int(bits[1]) ?? -1, length - 1)
        guard end >= start else { return nil }
        return start...end
    }

    /// 使用 `FileHandle` 仅读取请求的字节闭区间，避免大 PDF/CBZ 被整文件映射进内存。
    static func readFileSlice(at file: URL, range: ClosedRange<Int>) throws -> Data {
        let wanted = range.upperBound - range.lowerBound + 1
        guard wanted > 0 else { return Data() }
        let fh = try FileHandle(forReadingFrom: file)
        defer { try? fh.close() }
        try fh.seek(toOffset: UInt64(range.lowerBound))
        var out = Data()
        out.reserveCapacity(min(wanted, 4 * 1024 * 1024))
        var remaining = wanted
        while remaining > 0 {
            let step = min(remaining, 256 * 1024)
            guard let chunk = try fh.read(upToCount: step), !chunk.isEmpty else { break }
            out.append(chunk)
            remaining -= chunk.count
        }
        return out
    }

    private func isTaskActive(_ taskID: ObjectIdentifier) -> Bool {
        taskLock.lock()
        defer { taskLock.unlock() }
        return activeTasks.contains(taskID)
    }

    func webView(_ webView: WKWebView, start task: WKURLSchemeTask) {
        let taskID = ObjectIdentifier(task)
        taskLock.lock()
        activeTasks.insert(taskID)
        taskLock.unlock()
        guard let url = task.request.url, url.host == Self.host else {
            respond(task, status: 404, mime: "text/plain", body: Data("not found".utf8))
            return
        }
        if handleStreamEpub(url: url, task: task) { return }
        guard let file = resolve(path: url.path) else {
            respond(task, status: 404, mime: "text/plain", body: Data("not found".utf8))
            return
        }
        let rangeHeader = task.request.value(forHTTPHeaderField: "Range")
        let mime = Self.mimeType(forExtension: file.pathExtension)
        let box = SchemeTaskBox(task: task)
        ioQueue.async { [weak self] in
            guard let self, self.isTaskActive(taskID) else { return }
            guard let attrs = try? FileManager.default.attributesOfItem(atPath: file.path),
                  let sizeNum = attrs[.size] as? NSNumber else {
                self.deliverOnMain(box, status: 404, mime: "text/plain", body: Data("missing".utf8))
                return
            }
            let fileLength = Int(sizeNum.int64Value)
            if let rangeHeader, !rangeHeader.trimmingCharacters(in: .whitespaces).isEmpty {
                if let range = Self.parseRange(rangeHeader, length: fileLength) {
                    guard let slice = try? Self.readFileSlice(at: file, range: range) else {
                        self.deliverOnMain(box, status: 404, mime: "text/plain", body: Data("missing".utf8))
                        return
                    }
                    let endByte = range.lowerBound + max(0, slice.count - 1)
                    self.deliverOnMain(box, status: 206, mime: mime, body: slice, extra: [
                        "Content-Range": "bytes \(range.lowerBound)-\(endByte)/\(fileLength)",
                    ])
                    return
                }
                let trimmed = rangeHeader.trimmingCharacters(in: .whitespaces).lowercased()
                if trimmed.hasPrefix("bytes="), !trimmed.contains(",") {
                    self.deliverOnMain(box, status: 416, mime: "text/plain", body: Data(), extra: [
                        "Content-Range": "bytes */\(fileLength)",
                    ])
                    return
                }
            }
            guard let data = try? Data(contentsOf: file, options: [.mappedIfSafe]) else {
                self.deliverOnMain(box, status: 404, mime: "text/plain", body: Data("missing".utf8))
                return
            }
            self.deliverOnMain(box, status: 200, mime: mime, body: data)
        }
    }

    private func handleStreamEpub(url: URL, task: WKURLSchemeTask) -> Bool {
        let rawPath = url.path(percentEncoded: true)
        let rawParts = rawPath.split(separator: "/", omittingEmptySubsequences: true).map(String.init)
        guard rawParts.count >= 3, rawParts[0] == "epub", let bookId = Int(rawParts[1]), bookId != 0 else {
            return false
        }
        let taskID = ObjectIdentifier(task)
        let epubURL = store.localURL(for: bookId, ext: "epub")
        let box = SchemeTaskBox(task: task)
        if rawParts.count == 3, rawParts[2] == "manifest.json" {
            ioQueue.async { [weak self] in
                guard let self, self.isTaskActive(taskID) else { return }
                guard let archive = BookEpubStreamArchive.open(fileURL: epubURL) else {
                    self.deliverOnMain(box, status: 404, mime: "text/plain", body: Data("archive unavailable".utf8))
                    return
                }
                let sizes = archive.entries.mapValues { Int($0.uncompressedSize) }
                let payload: [String: Any] = ["sizes": sizes]
                if let data = try? JSONSerialization.data(withJSONObject: payload) {
                    self.deliverOnMain(box, status: 200, mime: "application/json", body: data)
                } else {
                    self.deliverOnMain(box, status: 500, mime: "text/plain", body: Data("encode error".utf8))
                }
            }
            return true
        }
        if rawParts.count >= 4, rawParts[2] == "entry" {
            let entryPath = rawParts.dropFirst(3).map { $0.removingPercentEncoding ?? $0 }.joined(separator: "/")
            guard !entryPath.isEmpty, !entryPath.contains("..") else {
                respond(task, status: 400, mime: "text/plain", body: Data("bad entry".utf8))
                return true
            }
            ioQueue.async { [weak self] in
                guard let self, self.isTaskActive(taskID) else { return }
                guard let archive = BookEpubStreamArchive.open(fileURL: epubURL) else {
                    self.deliverOnMain(box, status: 404, mime: "text/plain", body: Data("archive unavailable".utf8))
                    return
                }
                guard let body = archive.readEntry(named: entryPath) else {
                    self.deliverOnMain(box, status: 404, mime: "text/plain", body: Data("entry missing".utf8))
                    return
                }
                let ext = (entryPath as NSString).pathExtension
                self.deliverOnMain(box, status: 200, mime: Self.mimeType(forExtension: ext), body: body)
            }
            return true
        }
        return false
    }

    func webView(_ webView: WKWebView, stop task: WKURLSchemeTask) {
        taskLock.lock()
        activeTasks.remove(ObjectIdentifier(task))
        taskLock.unlock()
    }

    private func deliverOnMain(_ box: SchemeTaskBox, status: Int, mime: String, body: Data, extra: [String: String] = [:]) {
        DispatchQueue.main.async { [weak self] in
            self?.respond(box.task, status: status, mime: mime, body: body, extra: extra)
        }
    }

    private func respond(_ task: WKURLSchemeTask, status: Int, mime: String, body: Data, extra: [String: String] = [:]) {
        let taskID = ObjectIdentifier(task)
        guard isTaskActive(taskID) else { return }
        var headers = [
            "Content-Type": mime,
            "Content-Length": "\(body.count)",
            "Accept-Ranges": "bytes",
            "Cache-Control": "no-store",
            "Access-Control-Allow-Origin": "*",
        ]
        headers.merge(extra) { _, new in new }
        guard let url = task.request.url,
              let resp = HTTPURLResponse(url: url, statusCode: status, httpVersion: "HTTP/1.1", headerFields: headers) else {
            taskLock.lock()
            activeTasks.remove(taskID)
            taskLock.unlock()
            return
        }
        guard isTaskActive(taskID) else { return }
        task.didReceive(resp)
        guard isTaskActive(taskID) else { return }
        if !body.isEmpty {
            task.didReceive(body)
        }
        taskLock.lock()
        let shouldFinish = activeTasks.remove(taskID) != nil
        taskLock.unlock()
        guard shouldFinish else { return }
        task.didFinish()
    }
}

private final class SchemeTaskBox: @unchecked Sendable {
    let task: WKURLSchemeTask
    init(task: WKURLSchemeTask) { self.task = task }
}

// MARK: - 桥：原生 ⇄ <foliate-view>

struct ReaderTocEntry: Identifiable, Hashable {
    var id: Int
    var label: String
    var href: String
    var depth: Int
}

struct ReaderSelection: Equatable {
    var cfi: String
    var quote: String
    var chapterTitle: String
    var rect: CGRect?
    var pIdx: Int? = nil
    var paragraph: String = ""
}

struct ReaderWordTap: Equatable {
    var surface: String
    var sentence: String = ""
    var paragraph: String = ""
    var pIdx: Int? = nil
    var chapterIndex: Int = 0
    var rect: CGRect? = nil
}

struct ReaderSearchHit: Decodable, Identifiable, Equatable {
    struct Excerpt: Decodable, Equatable {
        var pre: String
        var match: String
        var post: String
    }

    var cfi: String
    var chapterTitle: String
    var excerpt: Excerpt
    var id: String { cfi }
}

struct ReaderBookmarkLocation: Equatable {
    var cfi = ""
    var ids: [Int] = []
    var excerpt = ""
}

enum ReaderEvent: Equatable {
    case bridgeReady
    case relocate(cfi: String, fraction: Double, chapterTitle: String, pageLabel: String, tocHref: String, selecting: Bool = false)
    case section(vertical: Bool)
    case tap(center: Bool)
    case edgeTap(left: Bool)
    case turned(moved: Bool)
    case history(canGoBack: Bool)
    case bookmarkLocation(ReaderBookmarkLocation)
    case searchResults(requestID: Int, hits: [ReaderSearchHit], done: Bool, failed: Bool)
    case layoutError(String)
    case selection(ReaderSelection)
    case selectionCleared
    case selectionState(active: Bool)
    case highlightTap(cfi: String)
    case cueTap(BookEnhancementCue)
    case wordTap(ReaderWordTap)
    case imageTap(dataURL: String)
    case footnote(String)
    case chapterContext(index: Int, excerpt: String)
    case externalLink(String)
    case error(String)

    static func parse(_ body: Any) -> ReaderEvent? {
        guard let d = body as? [String: Any], let type = d["type"] as? String else { return nil }
        func s(_ k: String) -> String { (d[k] as? String) ?? "" }
        func rect(_ any: Any?) -> CGRect? {
            guard let r = any as? [String: Any],
                  let x = (r["x"] as? NSNumber)?.doubleValue, let y = (r["y"] as? NSNumber)?.doubleValue,
                  let w = (r["width"] as? NSNumber)?.doubleValue, let h = (r["height"] as? NSNumber)?.doubleValue else { return nil }
            return CGRect(x: x, y: y, width: w, height: h)
        }
        switch type {
        case "bridgeReady": return .bridgeReady
        case "relocate":
            return .relocate(cfi: s("cfi"), fraction: (d["fraction"] as? NSNumber)?.doubleValue ?? 0,
                             chapterTitle: s("chapterTitle"), pageLabel: s("pageLabel"), tocHref: s("tocHref"),
                             selecting: (d["selecting"] as? Bool) ?? false)
        case "section": return .section(vertical: (d["vertical"] as? Bool) ?? false)
        case "tap": return .tap(center: s("zone") == "center")
        case "edgeTap": return .edgeTap(left: s("zone") == "left")
        case "turned": return .turned(moved: d["moved"] as? Bool ?? false)
        case "history": return .history(canGoBack: d["canGoBack"] as? Bool ?? false)
        case "bookmarkLocation":
            return .bookmarkLocation(ReaderBookmarkLocation(cfi: s("cfi"), ids: d["ids"] as? [Int] ?? [], excerpt: s("excerpt")))
        case "searchResults":
            guard let id = d["requestID"] as? Int,
                  let items = d["hits"], let data = try? JSONSerialization.data(withJSONObject: items),
                  let hits = try? JSONDecoder().decode([ReaderSearchHit].self, from: data) else { return nil }
            return .searchResults(requestID: id, hits: hits, done: d["done"] as? Bool ?? false, failed: d["failed"] as? Bool ?? false)
        case "layoutError": return .layoutError(s("message"))
        case "selection":
            guard !s("cfi").isEmpty, !s("quote").isEmpty else { return nil }
            return .selection(ReaderSelection(
                cfi: s("cfi"),
                quote: s("quote"),
                chapterTitle: s("chapterTitle"),
                rect: rect(d["rect"]),
                pIdx: (d["pIdx"] as? NSNumber)?.intValue,
                paragraph: s("paragraph")
            ))
        case "selectionCleared": return .selectionCleared
        case "selectionState": return .selectionState(active: (d["active"] as? Bool) ?? false)
        case "highlightTap": return .highlightTap(cfi: s("cfi"))
        case "cueTap":
            guard let cueObj = d["cue"],
                  let data = try? JSONSerialization.data(withJSONObject: cueObj),
                  let cue = try? LifeJSON.decode(BookEnhancementCue.self, from: data) else { return nil }
            return .cueTap(cue)
        case "wordTap":
            guard !s("surface").isEmpty else { return nil }
            return .wordTap(ReaderWordTap(
                surface: s("surface"),
                sentence: s("sentence"),
                paragraph: s("paragraph"),
                pIdx: (d["pIdx"] as? NSNumber)?.intValue,
                chapterIndex: (d["chapterIndex"] as? NSNumber)?.intValue ?? 0,
                rect: rect(d["rect"])
            ))
        case "imageTap":
            let url = s("dataURL")
            return url.isEmpty ? nil : .imageTap(dataURL: url)
        case "footnote": return .footnote(s("text"))
        case "chapterContext":
            return .chapterContext(index: (d["index"] as? NSNumber)?.intValue ?? 0, excerpt: s("excerpt"))
        case "externalLink": return .externalLink(s("href"))
        case "error": return .error(s("message"))
        default: return nil
        }
    }
}

/// 原生侧对阅读器的唯一句柄：调 window.reader.*，收 readerBridge 消息，驱动原生 120Hz 翻页。
