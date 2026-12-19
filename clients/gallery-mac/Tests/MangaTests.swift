import AppKit
import Foundation
import ImageIO
import UniformTypeIdentifiers
import XCTest

private final class MockMangaURLProtocol: URLProtocol {
    static let lock = NSLock()
    static var handler: ((URLRequest) throws -> (HTTPURLResponse, Data))?

    override class func canInit(with request: URLRequest) -> Bool { true }
    override class func canonicalRequest(for request: URLRequest) -> URLRequest { request }

    override func startLoading() {
        let current = Self.lock.withLock { Self.handler }
        guard let current else {
            client?.urlProtocol(self, didFailWithError: URLError(.badServerResponse))
            return
        }
        do {
            let (resp, data) = try current(request)
            client?.urlProtocol(self, didReceive: resp, cacheStoragePolicy: .notAllowed)
            client?.urlProtocol(self, didLoad: data)
            client?.urlProtocolDidFinishLoading(self)
        } catch {
            client?.urlProtocol(self, didFailWithError: error)
        }
    }

    override func stopLoading() {}
}

private final class StubMangaAuthProvider: GalleryAuthSessionProvider, @unchecked Sendable {
    let baseURL: URL
    var status: GalleryAuthStatus
    var sessionToken: String?

    init(baseURL: URL = galleryBase, status: GalleryAuthStatus = .authenticated(method: .oidc), token: String? = "oidc_manga_tok") {
        self.baseURL = baseURL
        self.status = status
        self.sessionToken = token
    }

    func restoreSession() async -> GalleryAuthStatus { status }
    func signInWithPasskey() async throws {}
    func signInWithOIDC() async throws {}
    func signOut() async { status = .unauthenticated; sessionToken = nil }
}

private final class StubMangaAPI: MangaAPIProviding, @unchecked Sendable {
    private let lock = NSLock()
    var shelfResult: Result<[MangaBook], Error> = .success([])
    var pageCounts: [String: Int] = [:]
    var pageDataHandler: ((Int, Int, Int) async throws -> Data)?
    var savedOps: [MangaPendingOp] = []
    var saveError: Error?

    func fetchShelf() async throws -> [MangaBook] {
        try lock.withLock { shelfResult }.get()
    }

    func saveOperation(_ op: MangaPendingOp) async throws {
        if let err = lock.withLock({ saveError }) {
            throw err
        }
        lock.withLock { savedOps.append(op) }
    }

    func fetchCatalog(source: MangaSource, page: Int, query: String) async throws -> MangaCatalogPage {
        MangaCatalogPage(items: [], more: false)
    }

    func fetchInfo(bookID: Int) async throws -> MangaBookInfo {
        MangaBookInfo(author: "仲谷鳰", description: "测试简介", status: "COMPLETED")
    }

    func fetchChapters(bookID: Int) async throws -> [MangaChapter] {
        []
    }

    func fetchPageCount(bookID: Int, chapterID: Int) async throws -> Int {
        let key = "\(bookID)/\(chapterID)"
        guard let count = lock.withLock({ pageCounts[key] }) else {
            throw GalleryError(message: "章节不存在", status: 404)
        }
        return count
    }

    func fetchPageData(bookID: Int, chapterID: Int, page: Int) async throws -> Data {
        if let handler = lock.withLock({ pageDataHandler }) {
            return try await handler(bookID, chapterID, page)
        }
        return MangaTests.makeValidPNG(width: 4, height: 6)
    }

    func coverPath(bookID: Int) -> String { "/api/books/manga/\(bookID)/cover" }
    func pagePath(bookID: Int, chapterID: Int, page: Int) -> String { "/api/books/manga/\(bookID)/\(chapterID)/\(page)" }
}

final class MangaTests: XCTestCase {
    private var tempDirs: [URL] = []

    override func tearDown() {
        MockMangaURLProtocol.lock.withLock { MockMangaURLProtocol.handler = nil }
        for dir in tempDirs {
            try? FileManager.default.removeItem(at: dir)
        }
        tempDirs.removeAll()
        super.tearDown()
    }

    private func makeTempDir(_ name: String) throws -> URL {
        let dir = FileManager.default.temporaryDirectory
            .appendingPathComponent("GalleryMangaTests-\(name)-\(UUID().uuidString)", isDirectory: true)
        try FileManager.default.createDirectory(at: dir, withIntermediateDirectories: true)
        tempDirs.append(dir)
        return dir
    }

    private func makeMockSession() -> URLSession {
        let cfg = URLSessionConfiguration.ephemeral
        cfg.protocolClasses = [MockMangaURLProtocol.self]
        cfg.httpShouldSetCookies = false
        cfg.httpCookieAcceptPolicy = .never
        return URLSession(configuration: cfg)
    }

    private func bodyData(of request: URLRequest) -> Data {
        if let body = request.httpBody { return body }
        guard let stream = request.httpBodyStream else { return Data() }
        stream.open()
        defer { stream.close() }
        var out = Data()
        var buf = [UInt8](repeating: 0, count: 4096)
        while stream.hasBytesAvailable {
            let n = stream.read(&buf, maxLength: buf.count)
            if n > 0 { out.append(buf, count: n) } else { break }
        }
        return out
    }

    static func makeValidPNG(width: Int = 8, height: Int = 12) -> Data {
        let colorSpace = CGColorSpaceCreateDeviceRGB()
        let bitmapInfo = CGImageAlphaInfo.premultipliedLast.rawValue
        let ctx = CGContext(
            data: nil,
            width: width,
            height: height,
            bitsPerComponent: 8,
            bytesPerRow: width * 4,
            space: colorSpace,
            bitmapInfo: bitmapInfo
        )!
        ctx.setFillColor(red: 0.2, green: 0.4, blue: 0.8, alpha: 1)
        ctx.fill(CGRect(x: 0, y: 0, width: width, height: height))
        let cg = ctx.makeImage()!
        let mutable = NSMutableData()
        let dest = CGImageDestinationCreateWithData(mutable, UTType.png.identifier as CFString, 1, nil)!
        CGImageDestinationAddImage(dest, cg, nil)
        CGImageDestinationFinalize(dest)
        return mutable as Data
    }

    // MARK: - 1. 书架解码与章节分组

    func testShelfDecodingHandlesFullAndPartialPayloadAndChapterGrouping() throws {
        let json = """
        {
          "items": [
            {
              "id": 101,
              "title": "终将成为你",
              "lang": "copy",
              "pinned": true,
              "addedAt": 1734000000000,
              "progress": {
                "chapter": { "id": 12, "title": "第12话" },
                "page": 17,
                "count": 36,
                "at": 1734000123456
              },
              "positions": {
                "12": [17, 36],
                "11": [31, 32]
              },
              "marks": {
                "12-17": {
                  "chapter": { "id": 12, "title": "第12话" },
                  "page": 17,
                  "count": 36,
                  "at": 1734000123999
                }
              }
            },
            {
              "id": 202,
              "title": "极简条目"
            }
          ]
        }
        """
        let decoded = try JSONDecoder().decode(MangaShelfResponse.self, from: Data(json.utf8))
        XCTAssertEqual(decoded.items.count, 2)

        let first = decoded.items[0]
        XCTAssertEqual(first.id, 101)
        XCTAssertEqual(first.title, "终将成为你")
        XCTAssertEqual(first.lang, "copy")
        XCTAssertEqual(first.sourceLabel, "拷贝漫画")
        XCTAssertTrue(first.pinned)
        XCTAssertEqual(first.progress?.chapter.id, 12)
        XCTAssertEqual(first.progress?.page, 17)
        XCTAssertEqual(first.progress?.percent, 50)
        XCTAssertEqual(first.progress?.displayText, "第12话 · 18 / 36 页")
        XCTAssertEqual(first.chapterPosition(12)?.page, 17)
        XCTAssertEqual(first.chapterPosition(12)?.count, 36)
        XCTAssertTrue(first.hasMark(chapterID: 12, page: 17))
        XCTAssertFalse(first.hasMark(chapterID: 12, page: 0))

        let minimal = decoded.items[1]
        XCTAssertEqual(minimal.id, 202)
        XCTAssertEqual(minimal.lang, "copy")
        XCTAssertFalse(minimal.pinned)
        XCTAssertNil(minimal.progress)
        XCTAssertTrue(minimal.positions.isEmpty)
        XCTAssertTrue(minimal.marks.isEmpty)

        // 章节分组与标题清洗
        let vol = MangaChapter(id: 1, title: "单行本：第1卷", locked: false)
        let serial = MangaChapter(id: 2, title: "第2话", locked: false)
        let extra = MangaChapter(id: 3, title: "番外 · 特典", locked: true)
        XCTAssertEqual(MangaChapterGroup.classify(vol), .volume)
        XCTAssertEqual(vol.shortTitle, "第1卷")
        XCTAssertEqual(MangaChapterGroup.classify(serial), .serial)
        XCTAssertEqual(MangaChapterGroup.classify(extra), .extra)
    }

    // MARK: - 2. 离线存储连续前缀不变量与删除

    func testOfflineStoreContiguousPrefixCrashRecoveryValidationAndDelete() throws {
        let root = try makeTempDir("offline-store")
        let store = MangaOfflineStore(rootDirectory: root)
        let book = MangaBookSummary(id: 77, title: "思慕雪的热带鱼", lang: "ja")
        let chapter = MangaChapter(id: 5, title: "第5话")
        let key = MangaOfflineEntry.makeKey(bookID: 77, chapterID: 5)
        let png = Self.makeValidPNG()

        let prepared = try store.prepareEntry(book: book, chapter: chapter, count: 4)
        XCTAssertEqual(prepared.saved, 0)
        XCTAssertEqual(prepared.count, 4)

        // 非法非图片数据必须拒绝落盘，且 saved 不推进
        XCTAssertThrowsError(try store.appendNextPage(key: key, pageIndex: 0, data: Data("<html>502</html>".utf8))) { err in
            XCTAssertEqual(err as? MangaOfflineStoreError, .invalidImageData)
        }
        XCTAssertEqual(store.entry(forKey: key)?.saved, 0)

        // 跳页写入必须拒绝
        XCTAssertThrowsError(try store.appendNextPage(key: key, pageIndex: 1, data: png)) { err in
            XCTAssertEqual(err as? MangaOfflineStoreError, .nonContiguousPage(expected: 0, got: 1))
        }

        // 连续写入第 0、1、2 页
        _ = try store.appendNextPage(key: key, pageIndex: 0, data: png)
        _ = try store.appendNextPage(key: key, pageIndex: 1, data: png)
        let afterThree = try store.appendNextPage(key: key, pageIndex: 2, data: png)
        XCTAssertEqual(afterThree.saved, 3)
        XCTAssertFalse(afterThree.isComplete)
        XCTAssertNotNil(store.pageFileURL(forKey: key, page: 0))
        XCTAssertNotNil(store.pageFileURL(forKey: key, page: 2))
        XCTAssertNil(store.pageFileURL(forKey: key, page: 3))

        // 验证本地 file:// 图片能被 ImageIO 正常解码
        let page0URL = try XCTUnwrap(store.pageFileURL(forKey: key, page: 0))
        let decodedCG = GalleryImages.decodeLocalImage(at: page0URL, maxPixel: 200)
        XCTAssertNotNil(decodedCG)

        // 模拟崩溃场景 A：写完了孤儿 page_00003.img 但 manifest 仍是 saved=3
        let orphanURL = store.rawPageURL(forKey: key, page: 3)
        try png.write(to: orphanURL, options: .atomic)
        XCTAssertTrue(FileManager.default.fileExists(atPath: orphanURL.path))

        let reloadedA = MangaOfflineStore(rootDirectory: root)
        XCTAssertEqual(reloadedA.entry(forKey: key)?.saved, 3)
        XCTAssertFalse(FileManager.default.fileExists(atPath: orphanURL.path), "孤儿页文件应在启动自检时被清理")

        // 模拟崩溃场景 B：第 1 页意外丢失 -> 自检必须回退连续前缀到 saved=1，并清理第 2 页孤儿
        let page1URL = reloadedA.rawPageURL(forKey: key, page: 1)
        let page2URL = reloadedA.rawPageURL(forKey: key, page: 2)
        try FileManager.default.removeItem(at: page1URL)

        let reloadedB = MangaOfflineStore(rootDirectory: root)
        XCTAssertEqual(reloadedB.entry(forKey: key)?.saved, 1)
        XCTAssertNotNil(reloadedB.pageFileURL(forKey: key, page: 0))
        XCTAssertNil(reloadedB.pageFileURL(forKey: key, page: 1))
        XCTAssertFalse(FileManager.default.fileExists(atPath: page2URL.path))

        // 删除章节后磁盘目录与内存索引均彻底移除
        try reloadedB.delete(key: key)
        XCTAssertNil(reloadedB.entry(forKey: key))
        XCTAssertFalse(FileManager.default.fileExists(atPath: reloadedB.entryDirectory(forKey: key).path))
    }

    // MARK: - 3. 下载、暂停保留连续前缀、离线可读已下载部分、续传完成

    @MainActor
    func testDownloadPauseResumeAndOfflinePrefixReading() async throws {
        let offlineDir = try makeTempDir("dl-offline")
        let libDir = try makeTempDir("dl-lib")
        let store = MangaOfflineStore(rootDirectory: offlineDir)
        let api = StubMangaAPI()
        let book = MangaBook(id: 88, title: "孤独摇滚", lang: "copy")
        let chapter = MangaChapter(id: 3, title: "第3话")
        let key = MangaOfflineEntry.makeKey(bookID: 88, chapterID: 3)
        api.pageCounts[key] = 4

        let fetchedLock = NSLock()
        var fetchedPages: [Int] = []
        let png = Self.makeValidPNG()
        let reachedPage2 = expectation(description: "下载到达第2页时暂停")

        api.pageDataHandler = { _, _, page in
            fetchedLock.withLock { fetchedPages.append(page) }
            if page == 2 {
                reachedPage2.fulfill()
                // 等待被暂停取消
                try await Task.sleep(nanoseconds: 5_000_000_000)
            }
            return png
        }

        let manager = MangaDownloadManager(store: store, api: api)
        let firstTask = manager.startOrResume(book: book.summary, chapter: chapter)
        await fulfillment(of: [reachedPage2], timeout: 3.0)
        manager.pause(key: key)
        await firstTask.value

        // 暂停后应严格保留前 2 页连续前缀
        let pausedEntry = try XCTUnwrap(store.entry(forKey: key))
        XCTAssertEqual(pausedEntry.saved, 2)
        XCTAssertEqual(pausedEntry.count, 4)
        XCTAssertFalse(pausedEntry.isComplete)

        // 离线模式下（onlineCount == nil）可阅读已下载的前 2 页本地 file://
        let library = MangaLibraryStore(api: api, offlineStore: store, storageDirectory: libDir)
        let offlineResolved = try XCTUnwrap(library.resolveChapterPages(bookID: 88, chapterID: 3, onlineCount: nil))
        XCTAssertTrue(offlineResolved.isOfflineOnly)
        XCTAssertFalse(offlineResolved.isFullyOffline)
        XCTAssertEqual(offlineResolved.totalCount, 2)
        XCTAssertEqual(offlineResolved.offlinePrefixCount, 2)
        XCTAssertTrue(offlineResolved.pageURLs.allSatisfy { $0.hasPrefix("file://") })

        // 在线模式下前 2 页走本地 file://，后 2 页走在线 API
        let mixedResolved = try XCTUnwrap(library.resolveChapterPages(bookID: 88, chapterID: 3, onlineCount: 4))
        XCTAssertFalse(mixedResolved.isOfflineOnly)
        XCTAssertEqual(mixedResolved.totalCount, 4)
        XCTAssertTrue(mixedResolved.pageURLs[0].hasPrefix("file://"))
        XCTAssertTrue(mixedResolved.pageURLs[1].hasPrefix("file://"))
        XCTAssertEqual(mixedResolved.pageURLs[2], "/api/books/manga/88/3/2")
        XCTAssertEqual(mixedResolved.pageURLs[3], "/api/books/manga/88/3/3")

        // 续传下载：绝不重新请求已完成的前 2 页（0、1）
        fetchedLock.withLock { fetchedPages.removeAll() }
        api.pageDataHandler = { _, _, page in
            fetchedLock.withLock { fetchedPages.append(page) }
            return png
        }
        let resumeTask = manager.startOrResume(book: book.summary, chapter: chapter)
        await resumeTask.value

        XCTAssertEqual(fetchedLock.withLock { fetchedPages }, [2, 3])
        let doneEntry = try XCTUnwrap(store.entry(forKey: key))
        XCTAssertTrue(doneEntry.isComplete)
        XCTAssertEqual(doneEntry.saved, 4)

        let fullyOffline = try XCTUnwrap(library.resolveChapterPages(bookID: 88, chapterID: 3, onlineCount: nil))
        XCTAssertTrue(fullyOffline.isFullyOffline)
        XCTAssertEqual(fullyOffline.totalCount, 4)
        XCTAssertTrue(fullyOffline.pageURLs.allSatisfy { $0.hasPrefix("file://") })

        try manager.delete(key: key)
        XCTAssertNil(store.entry(forKey: key))
    }

    // MARK: - 4. 阅读进度本地记忆、待同步队列与服务端时间戳合并

    @MainActor
    func testProgressPersistenceServerSyncAndTimestampMerge() async throws {
        let offlineDir = try makeTempDir("prog-offline")
        let libDir = try makeTempDir("prog-lib")
        let store = MangaOfflineStore(rootDirectory: offlineDir)
        let auth = StubMangaAuthProvider(status: .authenticated(method: .oidc), token: "tok_manga_99")
        let client = MangaAPIClient(baseURL: galleryBase, authProvider: auth, urlSession: makeMockSession())

        let book = MangaBook(id: 501, title: "莉可丽丝", lang: "copy", pinned: true)
        let chapter = MangaChapter(id: 9, title: "第9话")

        // 先在本地离线写入进度（不同步）
        let library1 = MangaLibraryStore(api: client, offlineStore: store, storageDirectory: libDir)
        _ = library1.recordReadProgress(book: book, chapter: chapter, page: 14, count: 28, at: 2_000_000, syncImmediately: false)
        _ = library1.toggleMark(book: book, chapter: chapter, page: 14, count: 28, at: 2_000_001, syncImmediately: false)
        XCTAssertEqual(library1.pendingOperationCount(), 2)

        // 重建实例：应从磁盘恢复进度与待同步队列
        let library2 = MangaLibraryStore(api: client, offlineStore: store, storageDirectory: libDir)
        XCTAssertEqual(library2.resumePage(for: book, chapterID: 9), 14)
        XCTAssertEqual(library2.book(id: 501)?.hasMark(chapterID: 9, page: 14), true)
        XCTAssertEqual(library2.pendingOperationCount(), 2)

        // 联网同步：校验 POST /api/books/manga/shelf/501 携带 Cookie/Origin 与合法 JSON，并测试服务端较旧进度不会覆盖本地新进度
        var postedActions: [String] = []
        MockMangaURLProtocol.lock.withLock {
            MockMangaURLProtocol.handler = { [self] req in
                let url = req.url!
                XCTAssertEqual(req.value(forHTTPHeaderField: "Cookie"), "hk_oidc_session=tok_manga_99")
                if req.httpMethod == "POST", url.path == "/api/books/manga/shelf/501" {
                    XCTAssertEqual(req.value(forHTTPHeaderField: "Origin"), "https://hakoniwa.example.com")
                    let obj = try XCTUnwrap(try JSONSerialization.jsonObject(with: bodyData(of: req)) as? [String: Any])
                    let action = try XCTUnwrap(obj["action"] as? String)
                    postedActions.append(action)
                    XCTAssertEqual(obj["lang"] as? String, "copy")
                    XCTAssertEqual(obj["title"] as? String, "莉可丽丝")
                    let resp = HTTPURLResponse(url: url, statusCode: 200, httpVersion: "HTTP/1.1", headerFields: ["Content-Type": "application/json"])!
                    return (resp, Data("{\"ok\":true}".utf8))
                }
                if req.httpMethod == "GET", url.path == "/api/books/manga/shelf" {
                    // 服务端返回一个更旧的进度（at: 1_000_000 < 本地 2_000_000）以及另一本新书
                    let shelfJSON = """
                    {
                      "items": [
                        {
                          "id": 501,
                          "title": "莉可丽丝",
                          "lang": "copy",
                          "pinned": true,
                          "progress": {
                            "chapter": { "id": 9, "title": "第9话" },
                            "page": 3,
                            "count": 28,
                            "at": 1000000
                          },
                          "positions": { "9": [3, 28] }
                        },
                        {
                          "id": 502,
                          "title": "远端同步新书",
                          "lang": "ja",
                          "pinned": false
                        }
                      ]
                    }
                    """
                    let resp = HTTPURLResponse(url: url, statusCode: 200, httpVersion: "HTTP/1.1", headerFields: ["Content-Type": "application/json"])!
                    return (resp, Data(shelfJSON.utf8))
                }
                let resp = HTTPURLResponse(url: url, statusCode: 404, httpVersion: "HTTP/1.1", headerFields: nil)!
                return (resp, Data())
            }
        }

        let merged = try await library2.syncShelf()
        XCTAssertEqual(Set(postedActions), Set(["read", "mark"]))
        XCTAssertEqual(library2.pendingOperationCount(), 0)
        XCTAssertEqual(merged.count, 2)
        // 本地较新进度 14 页不应被服务端较旧的 3 页覆盖
        XCTAssertEqual(library2.book(id: 501)?.progress?.page, 14)
        XCTAssertEqual(library2.book(id: 502)?.title, "远端同步新书")

        // 阅读偏好持久化（使用独立 UserDefaults suite）
        let suiteName = "org.hakoniwa.gallery.tests.\(UUID().uuidString)"
        let defaults = try XCTUnwrap(UserDefaults(suiteName: suiteName))
        defer { defaults.removePersistentDomain(forName: suiteName) }
        var settings = MangaReaderSettings.load(book: book.summary, defaults: defaults)
        settings.layout = .horizontalStrip
        settings.rtl = false
        settings.brightness = 0.7
        settings.save(bookID: book.id, defaults: defaults)
        let loadedSettings = MangaReaderSettings.load(book: book.summary, defaults: defaults)
        XCTAssertEqual(loadedSettings, settings)
    }

    // MARK: - 5. 认证失败路径（401 不清本地缓存、下载立即中止且不写脏页）

    @MainActor
    func testAuthenticationFailurePreservesLocalLibraryAndAbortsDownload() async throws {
        let offlineDir = try makeTempDir("auth-offline")
        let libDir = try makeTempDir("auth-lib")
        let store = MangaOfflineStore(rootDirectory: offlineDir)
        let auth = StubMangaAuthProvider(status: .unauthenticated, token: nil)
        let client = MangaAPIClient(baseURL: galleryBase, authProvider: auth, urlSession: makeMockSession())

        let localBook = MangaBook(id: 300, title: "已缓存作品", lang: "copy", pinned: true)
        let chapter = MangaChapter(id: 1, title: "第1话")

        let library = MangaLibraryStore(api: client, offlineStore: store, storageDirectory: libDir)
        _ = library.recordReadProgress(book: localBook, chapter: chapter, page: 5, count: 20, at: 3_000_000, syncImmediately: false)

        MockMangaURLProtocol.lock.withLock {
            MockMangaURLProtocol.handler = { req in
                let resp = HTTPURLResponse(
                    url: req.url!,
                    statusCode: 401,
                    httpVersion: "HTTP/1.1",
                    headerFields: ["Content-Type": "application/json"]
                )!
                return (resp, Data("{\"detail\":\"请先登录箱庭\"}".utf8))
            }
        }

        // 1) 同步书架遇到 401：明确抛 GalleryError(status: 401)，但本地书架与待同步队列完好无损
        do {
            _ = try await library.syncShelf()
            XCTFail("未登录应抛出 401 错误")
        } catch let err as GalleryError {
            XCTAssertEqual(err.status, 401)
            XCTAssertEqual(err.message, "请先登录箱庭")
        }
        XCTAssertTrue(library.isUsingLocalFallback)
        XCTAssertEqual(library.book(id: 300)?.progress?.page, 5)
        XCTAssertEqual(library.pendingOperationCount(), 1)

        // 2) 下载器遇到 401：立刻中止、触发 onAuthRequired、不写脏页
        let manager = MangaDownloadManager(store: store, api: client)
        var authTriggered = false
        manager.onAuthRequired = { authTriggered = true }

        let task = manager.startOrResume(book: localBook.summary, chapter: chapter)
        await task.value

        XCTAssertTrue(authTriggered)
        XCTAssertEqual(manager.lastError, "请先登录箱庭")
        XCTAssertNil(store.entry(bookID: 300, chapterID: 1), "401 失败不应写入空的或脏的离线目录")
    }

    // MARK: - 6. 下载遇坏图/非图片响应不破坏连续前缀 & 阅读版式桥接

    @MainActor
    func testDownloadAbortsOnCorruptPageWithoutAdvancingPrefixAndReaderLayoutBridge() async throws {
        let offlineDir = try makeTempDir("corrupt-offline")
        let store = MangaOfflineStore(rootDirectory: offlineDir)
        let api = StubMangaAPI()
        let book = MangaBookSummary(id: 610, title: "坏图回退测试", lang: "copy")
        let chapter = MangaChapter(id: 2, title: "第2话")
        let key = MangaOfflineEntry.makeKey(bookID: 610, chapterID: 2)
        api.pageCounts[key] = 3

        let png = Self.makeValidPNG()
        api.pageDataHandler = { _, _, page in
            if page == 1 {
                return Data("not-an-image".utf8)
            }
            return png
        }

        let manager = MangaDownloadManager(store: store, api: api)
        let task = manager.startOrResume(book: book, chapter: chapter)
        await task.value

        let entry = try XCTUnwrap(store.entry(forKey: key))
        XCTAssertEqual(entry.saved, 1, "第 2 页坏图不得推进连续前缀")
        XCTAssertNotNil(store.pageFileURL(forKey: key, page: 0))
        XCTAssertNil(store.pageFileURL(forKey: key, page: 1))
        XCTAssertNotNil(manager.lastError)

        // 验证 ReaderStrip 所需的 GalleryPrefs 与 GalleryItem 桥接
        let verticalPrefs = MangaReaderLayout.verticalStrip.makeReaderPrefs()
        XCTAssertEqual(verticalPrefs.readerMode, "scroll")
        XCTAssertEqual(verticalPrefs.readerFit, "width")

        let horizontalPrefs = MangaReaderLayout.horizontalStrip.makeReaderPrefs()
        XCTAssertEqual(horizontalPrefs.readerMode, "hlist")

        let fitPrefs = MangaReaderLayout.fitPage.makeReaderPrefs()
        XCTAssertEqual(fitPrefs.readerMode, "scroll")
        XCTAssertEqual(fitPrefs.readerFit, "height")

        let item = GalleryItem(mangaChapterKey: key, title: chapter.title, pageURLs: ["file:///tmp/0.img", "/api/books/manga/610/2/1"])
        XCTAssertEqual(item.pageCount, 2)
        XCTAssertEqual(item.regularURL(page: 0), "file:///tmp/0.img")
        XCTAssertEqual(item.regularURL(page: 1), "/api/books/manga/610/2/1")
        XCTAssertEqual(GalleryAPI.shared.url("file:///tmp/0.img")?.isFileURL, true)
    }

    func testCorruptManifestDirectoryCleanedOnStartup() throws {
        let root = try makeTempDir("corrupt-manifest")
        let badDir = root
            .appendingPathComponent("entries", isDirectory: true)
            .appendingPathComponent("999_1", isDirectory: true)
        try FileManager.default.createDirectory(at: badDir, withIntermediateDirectories: true)
        try Data("{corrupt-json".utf8).write(to: badDir.appendingPathComponent("manifest.json"))

        let store = MangaOfflineStore(rootDirectory: root)
        XCTAssertTrue(store.allEntries().isEmpty)
        XCTAssertFalse(FileManager.default.fileExists(atPath: badDir.path), "损坏的离线目录应在启动时自动清理")
    }

    @MainActor
    func testMultiChapterQueueAndTransientPageRetry() async throws {
        let root = try makeTempDir("queue-retry")
        let store = MangaOfflineStore(rootDirectory: root)
        let api = StubMangaAPI()
        let book = MangaBookSummary(id: 700, title: "排队重试测试", lang: "copy")
        let ch1 = MangaChapter(id: 1, title: "第1话")
        let ch2 = MangaChapter(id: 2, title: "第2话")
        let key1 = MangaOfflineEntry.makeKey(bookID: 700, chapterID: 1)
        let key2 = MangaOfflineEntry.makeKey(bookID: 700, chapterID: 2)
        api.pageCounts[key1] = 2
        api.pageCounts[key2] = 2

        let lock = NSLock()
        var ch1Page0Attempts = 0
        let png = Self.makeValidPNG()
        let ch1Started = expectation(description: "第1话开始拉取")
        let ch2Done = expectation(description: "第2话排队完成后落盘")

        api.pageDataHandler = { _, chID, page in
            if chID == 1 && page == 0 {
                let n = lock.withLock { () -> Int in
                    ch1Page0Attempts += 1
                    return ch1Page0Attempts
                }
                if n == 1 {
                    ch1Started.fulfill()
                    throw GalleryError(message: "临时波动", status: 502)
                }
            }
            return png
        }

        let manager = MangaDownloadManager(store: store, api: api)
        var didFulfill = false
        manager.onChange = {
            if !didFulfill, store.entry(forKey: key2)?.isComplete == true {
                didFulfill = true
                ch2Done.fulfill()
            }
        }

        _ = manager.startOrResume(book: book, chapter: ch1)
        await fulfillment(of: [ch1Started], timeout: 3.0)
        // 在第1话仍在下载/重试时加入第2话 -> 应排队而不是掐断第1话
        _ = manager.startOrResume(book: book, chapter: ch2)
        XCTAssertTrue(manager.isQueued(key: key2))

        await fulfillment(of: [ch2Done], timeout: 5.0)
        XCTAssertEqual(store.entry(forKey: key1)?.isComplete, true)
        XCTAssertEqual(store.entry(forKey: key2)?.isComplete, true)
        XCTAssertEqual(lock.withLock { ch1Page0Attempts }, 2)
    }
}
