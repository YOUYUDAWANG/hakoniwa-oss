import XCTest
import AppKit
import PDFKit
import WebKit
@testable import ShuxiMac

final class ShuxiMacTests: XCTestCase {

    func testAccountScopesUseSeparateLocalProgressAndResetDoesNotProjectOldShelf() async throws {
        let root = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString, isDirectory: true)
        try FileManager.default.createDirectory(at: root, withIntermediateDirectories: true)
        defer { try? FileManager.default.removeItem(at: root) }

        let server = "https://hakoniwa.example.com"
        let scopeA = ShuxiAccountStorage.scope(server: server, accountName: "主人")
        let scopeB = ShuxiAccountStorage.scope(server: server, accountName: "客人")
        XCTAssertNotEqual(scopeA, scopeB)
        XCTAssertEqual(scopeA, ShuxiAccountStorage.scope(server: server, accountName: "主人"))
        XCTAssertNotEqual(
            ShuxiAccountStorage.keychainAccount("shuxi_session", scope: scopeA),
            ShuxiAccountStorage.keychainAccount("shuxi_session", scope: scopeB)
        )

        let localA = ShuxiAccountStorage.makeLocalStore(scope: scopeA)
        let localB = ShuxiAccountStorage.makeLocalStore(scope: scopeB)
        XCTAssertNotEqual(localA.root.path, localB.root.path)
        localA.enqueue(PendingBookProgress(
            bookId: 11,
            cfi: "epubcfi(/6/8!/4/2/1:9)",
            fraction: 0.31,
            chapterTitle: "账号 A 的章节",
            chapterIndex: 4,
            pendingSeconds: 7,
            prefs: nil,
            updatedAt: Date(timeIntervalSince1970: 1_766_000_100),
            client: "mac"
        ))
        XCTAssertEqual(localA.pendingProgress()[11]?.chapterTitle, "账号 A 的章节")
        XCTAssertNil(localB.pendingProgress()[11])

        await MainActor.run {
            let shelf = BooksStore(local: localA, outbox: ShuxiAccountStorage.makeOutboxStore(scope: scopeA))
            shelf.library = [LibraryBook(id: 11, title: "账号 A 的书", fileExtension: "epub")]
            shelf.resetForAccount(local: localB, outbox: ShuxiAccountStorage.makeOutboxStore(scope: scopeB))
            XCTAssertTrue(shelf.library.isEmpty)
            XCTAssertNil(shelf.local.pendingProgress()[11])
            shelf.resetForAccount(local: localA, outbox: ShuxiAccountStorage.makeOutboxStore(scope: scopeA))
            XCTAssertEqual(shelf.local.pendingProgress()[11]?.fraction ?? 0, 0.31, accuracy: 0.0001)
        }
    }


    func testReaderUsesMacPrefsIdentityAndScopedBookStore() async throws {
        let root = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString, isDirectory: true)
        try FileManager.default.createDirectory(at: root, withIntermediateDirectories: true)
        defer { try? FileManager.default.removeItem(at: root) }
        let store = BookLocalStore(
            root: root.appendingPathComponent("books", isDirectory: true),
            coversDir: root.appendingPathComponent("covers", isDirectory: true),
            pendingURL: root.appendingPathComponent("pending.json")
        )
        await MainActor.run {
            XCTAssertEqual(ShuxiModel.readingClientID, "mac")
            let vm = MacEPUBReaderViewModel(book: LibraryBook(id: 21, title: " scoped ", fileExtension: "epub"), localStore: store)
            XCTAssertTrue(vm.controller.schemeHandler.store === store)
        }
    }

    func testInitialRelocationCannotWritePositionBeforeRemoteSettles() async throws {
        let root = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString, isDirectory: true)
        try FileManager.default.createDirectory(at: root, withIntermediateDirectories: true)
        defer { try? FileManager.default.removeItem(at: root) }
        let local = BookLocalStore(
            root: root.appendingPathComponent("books", isDirectory: true),
            coversDir: root.appendingPathComponent("covers", isDirectory: true),
            pendingURL: root.appendingPathComponent("pending.json")
        )
        let outbox = BookOutboxStore(url: root.appendingPathComponent("outbox.json"))
        let cache = LocalSnapshotCache(directory: root.appendingPathComponent("snapshots", isDirectory: true))
        await MainActor.run {
            let shelf = BooksStore(local: local, outbox: outbox)
            let life = ShuxiModel(books: shelf, snapshotCache: cache)
            let vm = MacEPUBReaderViewModel(book: LibraryBook(id: 22, title: "进度", fileExtension: "epub"), localStore: local)
            vm.opened = true
            vm.currentCFI = "epubcfi(/6/8!/4/2/1:35)"
            vm.currentFraction = 0.42
            vm.currentChapterTitle = "第三章"
            vm.currentChapterIndex = 3

            vm.remoteSettled = false
            vm.reportCurrent(life: life, force: true)
            XCTAssertNil(local.pendingProgress()[22], "远端位置还没核对完，初次排版事件不能落盘覆盖")

            vm.remoteSettled = true
            vm.reportCurrent(life: life, force: true)
            XCTAssertEqual(local.pendingProgress()[22]?.cfi, "epubcfi(/6/8!/4/2/1:35)")
            XCTAssertEqual(local.pendingProgress()[22]?.client, "mac")
        }
    }


    func testScopedAPIKeyIsAcceptedAsBooksCredential() {
        XCTAssertTrue(Me(kind: "owner", name: "主人", scopes: []).canUseBooks)
        XCTAssertTrue(Me(kind: "key", name: "shuxi", scopes: ["read", "write", "sealed"]).canUseBooks)
        XCTAssertFalse(Me(kind: "key", name: "readonly", scopes: ["read", "sealed"]).canUseBooks)
        XCTAssertFalse(Me(kind: "key", name: "writer", scopes: ["write"]).canUseBooks)
    }

    func testLoopbackRequestStillSendsBearerKeyAndNormalizesAccountScope() throws {
        let withKey = try LifeClient(server: "http://127.0.0.1:18891", key: "hk_test_secret", sessionToken: nil)
        let reqWithKey = try withKey.buildRequest("api/me", method: "GET", body: nil, owner: true)
        XCTAssertEqual(reqWithKey.value(forHTTPHeaderField: "Authorization"), "Bearer hk_test_secret")

        let noCred = try LifeClient(server: "http://127.0.0.1:18891", key: "", sessionToken: nil)
        let reqNoCred = try noCred.buildRequest("api/me", method: "GET", body: nil, owner: true)
        XCTAssertNil(reqNoCred.value(forHTTPHeaderField: "Authorization"))
        XCTAssertNil(reqNoCred.value(forHTTPHeaderField: "Cookie"))

        XCTAssertEqual(
            ShuxiAccountStorage.scope(server: "https://hakoniwa.example.com/", accountName: "主人"),
            ShuxiAccountStorage.scope(server: "https://hakoniwa.example.com", accountName: "主人")
        )
    }

    func testPendingProgressBodyCarriesMacClientIdentity() {
        let now = Date(timeIntervalSince1970: 1_766_000_000)
        var prefs = BookPrefs()
        prefs.font = 115
        let progress = PendingBookProgress(
            bookId: 42,
            cfi: "epubcfi(/6/8!/4/2/1:0)",
            fraction: 0.4,
            chapterTitle: "第三章",
            chapterIndex: 3,
            pendingSeconds: 61,
            prefs: prefs,
            updatedAt: now,
            client: "mac"
        )
        let body = progress.body(seconds: 60)
        XCTAssertEqual(body["client"] as? String, "mac")
        XCTAssertEqual(body["session_seconds"] as? Int, 60)
        XCTAssertEqual(body["chapter_index"] as? Int, 3)
        XCTAssertEqual((body["prefs"] as? [String: Any])?["font"] as? Int, 115)
    }

    func testLegacyPendingProgressDecodeStillDefaultsToIOS() throws {
        let json: [String: Any] = [
            "bookId": 7,
            "cfi": "epubcfi(/6/4!/2/1:0)",
            "fraction": 0.2,
            "chapterTitle": "第二章",
            "pendingSeconds": 12,
        ]
        let data = try JSONSerialization.data(withJSONObject: json)
        let decoded = try JSONDecoder().decode(PendingBookProgress.self, from: data)
        XCTAssertEqual(decoded.client, "ios")
        XCTAssertEqual(decoded.bookId, 7)
    }

    func testReaderSchemeRejectsTraversalAndServesBundledCore() throws {
        let root = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString, isDirectory: true)
        try FileManager.default.createDirectory(at: root, withIntermediateDirectories: true)
        defer { try? FileManager.default.removeItem(at: root) }
        try "core".write(to: root.appendingPathComponent("books-core.js"), atomically: true, encoding: .utf8)
        let bookRoot = root.appendingPathComponent("books", isDirectory: true)
        try FileManager.default.createDirectory(at: bookRoot, withIntermediateDirectories: true)
        let store = BookLocalStore(root: bookRoot, coversDir: root.appendingPathComponent("covers"), pendingURL: root.appendingPathComponent("pending.json"))
        let handler = BookSchemeHandler(bundleRoot: root, store: store)

        XCTAssertNil(handler.resolve(path: "../secrets"))
        XCTAssertNil(handler.resolve(path: "book/../secrets"))
        XCTAssertEqual(handler.resolve(path: "books-core.js")?.lastPathComponent, "books-core.js")
        XCTAssertEqual(handler.resolve(path: "book/12.epub")?.lastPathComponent, "12.epub")
    }

    func testKeyboardTurnDirectionMatchesSharedBooksCoreRule() async {
        let controller = await MainActor.run { MacFoliateReaderController() }
        await MainActor.run {
            controller.bookDir = "rtl"
            var prefs = BookPrefs()
            prefs.turnMode = .book
            XCTAssertEqual(controller.turnDirection(towardLeft: true, prefs: prefs), "next")
            XCTAssertEqual(controller.turnDirection(towardLeft: false, prefs: prefs), "prev")
            prefs.turnMode = .ltr
            XCTAssertEqual(controller.turnDirection(towardLeft: true, prefs: prefs), "prev")
            XCTAssertEqual(controller.turnDirection(towardLeft: false, prefs: prefs), "next")
        }
    }

    func testSameChapterHeadlessAnchorDoesNotOverwritePrecisePage() {
        var state = BookReadingState()
        state.cfi = "epubcfi(/6/8!/4/2/1:35)"
        state.fraction = 0.42
        let progress = PendingBookProgress(
            bookId: 1,
            cfi: "epubcfi(/6/8)",
            fraction: 0.1,
            chapterTitle: "第三章",
            chapterIndex: 3,
            pendingSeconds: 10,
            prefs: nil,
            updatedAt: Date(),
            client: "mac"
        )
        state.apply(progress)
        XCTAssertEqual(state.cfi, "epubcfi(/6/8!/4/2/1:35)")
        XCTAssertEqual(state.fraction, 0.42)
    }

    func testVerifyArchiveRejectsTruncatedEpubWithoutClobberingGoodCopy() throws {
        let root = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString, isDirectory: true)
        try FileManager.default.createDirectory(at: root, withIntermediateDirectories: true)
        defer { try? FileManager.default.removeItem(at: root) }
        let store = BookLocalStore(
            root: root.appendingPathComponent("books", isDirectory: true),
            coversDir: root.appendingPathComponent("covers", isDirectory: true),
            pendingURL: root.appendingPathComponent("pending.json")
        )

        let goodData = Self.makeMinimalEpub(title: "完整样书", lang: "zh", vertical: false)
        let goodTmp = root.appendingPathComponent("good.epub")
        try goodData.write(to: goodTmp)
        let installed = try store.install(tempFile: goodTmp, bookId: 301, ext: "epub", verifyArchive: true)
        let goodSize = store.localSize(bookId: 301, ext: "epub")
        XCTAssertEqual(installed.lastPathComponent, "301.epub")
        XCTAssertEqual(goodSize, Int64(goodData.count))

        // 截断的 ZIP：前 4 字节仍是 PK\x03\x04，但中央目录损坏，不能顶掉原有好副本。
        let truncated = Data([0x50, 0x4B, 0x03, 0x04]) + Data(repeating: 0x11, count: 64)
        let badTmp = root.appendingPathComponent("bad.epub")
        try truncated.write(to: badTmp)
        XCTAssertThrowsError(try store.install(tempFile: badTmp, bookId: 301, ext: "epub", verifyArchive: true)) { err in
            XCTAssertEqual(err as? BookLocalError, .badSignature("epub"))
        }
        XCTAssertEqual(store.localSize(bookId: 301, ext: "epub"), goodSize, "损坏下载绝不能覆盖原有可读副本")
    }

    func testPreOpenRelocateAndClosedViewModelDropStaleCallbacks() async throws {
        let root = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString, isDirectory: true)
        try FileManager.default.createDirectory(at: root, withIntermediateDirectories: true)
        defer { try? FileManager.default.removeItem(at: root) }
        let local = BookLocalStore(
            root: root.appendingPathComponent("books", isDirectory: true),
            coversDir: root.appendingPathComponent("covers", isDirectory: true),
            pendingURL: root.appendingPathComponent("pending.json")
        )
        let outbox = BookOutboxStore(url: root.appendingPathComponent("outbox.json"))
        let cache = LocalSnapshotCache(directory: root.appendingPathComponent("snapshots", isDirectory: true))
        let (vm, life) = await MainActor.run { () -> (MacEPUBReaderViewModel, ShuxiModel) in
            let life = ShuxiModel(books: BooksStore(local: local, outbox: outbox), snapshotCache: cache)
            let vm = MacEPUBReaderViewModel(book: LibraryBook(id: 302, title: "防漂移", fileExtension: "epub"), localStore: local)
            vm.currentCFI = "epubcfi(/6/6!/4/2/1:40)"
            vm.currentFraction = 0.55
            vm.opened = false

            // 初次排版未完成前的首页 relocate 不能覆盖原进度。
            vm.handle(.relocate(cfi: "epubcfi(/6/2!/4/2/1:0)", fraction: 0.0, chapterTitle: "封面", pageLabel: "1/1", tocHref: ""))
            XCTAssertEqual(vm.currentCFI, "epubcfi(/6/6!/4/2/1:40)")
            XCTAssertEqual(vm.currentFraction, 0.55, accuracy: 0.0001)
            return (vm, life)
        }

        // 快速切书关闭后，迟到的回调全部丢弃。
        await MainActor.run {
            vm.opened = true
            vm.finish(life: life)
        }
        // 收掉阅读器要等最后一次补传落定（进程说停就停，先 close 会连着丢掉脚本调用），
        // 所以这里等它落地再断言，不能拿 finish 的同步返回当「已经关完」。
        for _ in 0..<40 {
            let closed = await MainActor.run { vm.controller.isClosed }
            if closed { break }
            try await Task.sleep(for: .milliseconds(50))
        }
        await MainActor.run {
            XCTAssertTrue(vm.controller.isClosed)
            vm.controller.receive(["type": "relocate", "cfi": "epubcfi(/6/10!/4/2/1:0)", "fraction": 0.99, "chapterTitle": "迟到章节", "pageLabel": "9/9", "tocHref": ""])
            XCTAssertEqual(vm.currentCFI, "epubcfi(/6/6!/4/2/1:40)")
            XCTAssertEqual(vm.currentFraction, 0.55, accuracy: 0.0001)
        }
    }

    func testOfflineLookupUsesBuiltinDictionaryAndReportsMissingResourceExplicitly() async throws {
        let root = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString, isDirectory: true)
        try FileManager.default.createDirectory(at: root, withIntermediateDirectories: true)
        defer { try? FileManager.default.removeItem(at: root) }
        let local = BookLocalStore(
            root: root.appendingPathComponent("books", isDirectory: true),
            coversDir: root.appendingPathComponent("covers", isDirectory: true),
            pendingURL: root.appendingPathComponent("pending.json")
        )
        let emptyDict = BookOfflineDictionary(dbURL: root.appendingPathComponent("missing.db"))
        let outbox = BookOutboxStore(url: root.appendingPathComponent("outbox.json"))
        let cache = LocalSnapshotCache(directory: root.appendingPathComponent("snapshots", isDirectory: true))
        await MainActor.run {
            let life = ShuxiModel(books: BooksStore(local: local, outbox: outbox), snapshotCache: cache)
            var book = LibraryBook(id: 303, title: "日文竖排", fileExtension: "epub")
            book.language = "ja"
            let vm = MacEPUBReaderViewModel(book: book, localStore: local)

            // 1) 内置中日同形异义词在离线无词典包时也能 0ms 查到。
            vm.lookupContext = ReaderWordTap(surface: "遠慮", chapterIndex: 0)
            vm.lookupSelectionOrWord(life: life, dictionary: emptyDict)
            XCTAssertFalse(vm.lookupLoading)
            XCTAssertEqual(vm.lookupEntry?.surface, "遠慮")
            XCTAssertNil(vm.lookupUnavailableReason)

            // 2) 未收录词且离线无词典包时明确告知资源缺失。
            vm.lookupContext = ReaderWordTap(surface: "未収録テスト語", chapterIndex: 0)
            vm.lookupSelectionOrWord(life: life, dictionary: emptyDict)
            XCTAssertFalse(vm.lookupLoading)
            XCTAssertNil(vm.lookupEntry)
            XCTAssertTrue(vm.lookupUnavailableReason?.contains("尚未下载离线词典") == true)
        }
    }

    func testLiveWKWebViewOpensVerticalRubyAndHorizontalEpubAndRecoversAfterCorruptBook() async throws {
        let root = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString, isDirectory: true)
        try FileManager.default.createDirectory(at: root, withIntermediateDirectories: true)
        defer { try? FileManager.default.removeItem(at: root) }
        let store = BookLocalStore(
            root: root.appendingPathComponent("books", isDirectory: true),
            coversDir: root.appendingPathComponent("covers", isDirectory: true),
            pendingURL: root.appendingPathComponent("pending.json")
        )

        // 写 3 本样书：101 日文竖排含注音、102 横排中文、103 损坏 EPUB
        let jpData = Self.makeMinimalEpub(title: "桜の夜", lang: "ja", vertical: true)
        let jpTmp = root.appendingPathComponent("jp.epub")
        try jpData.write(to: jpTmp)
        _ = try store.install(tempFile: jpTmp, bookId: 101, ext: "epub", verifyArchive: true)

        let zhData = Self.makeMinimalEpub(title: "横排中文样本", lang: "zh", vertical: false)
        let zhTmp = root.appendingPathComponent("zh.epub")
        try zhData.write(to: zhTmp)
        _ = try store.install(tempFile: zhTmp, bookId: 102, ext: "epub", verifyArchive: true)

        let corruptURL = store.localURL(for: 103, ext: "epub")
        try Data([0x50, 0x4B, 0x03, 0x04, 0x00, 0x01, 0x02]).write(to: corruptURL)

        let controller = await MainActor.run { MacFoliateReaderController(store: store) }
        let window = await MainActor.run { () -> NSWindow in
            let w = NSWindow(
                contentRect: NSRect(x: 0, y: 0, width: 960, height: 680),
                styleMask: [.titled, .resizable],
                backing: .buffered,
                defer: false
            )
            w.isReleasedWhenClosed = false
            let config = WKWebViewConfiguration()
            config.setURLSchemeHandler(controller.schemeHandler, forURLScheme: BookSchemeHandler.scheme)
            let box = WeakEventBox(controller: controller)
            config.userContentController.add(box, name: "readerBridge")
            let webView = WKWebView(frame: NSRect(x: 0, y: 0, width: 960, height: 680), configuration: config)
            controller.webView = webView
            w.contentView = webView
            w.layoutIfNeeded()
            webView.load(URLRequest(url: BookSchemeHandler.bridgeURL))
            return w
        }

        // 等待 bridgeReady
        var ready = false
        await MainActor.run {
            controller.onEvent = { ev in
                if case .bridgeReady = ev { ready = true }
            }
        }
        for _ in 0..<80 {
            if ready { break }
            try await Task.sleep(for: .milliseconds(50))
        }
        XCTAssertTrue(ready, "reader-bridge.html 应在同源 hakoniwa-book:// 下就绪")

        // 1) 打开日文竖排含注音 EPUB
        let openStart = Date()
        let jpRes = try await controller.open(
            url: BookSchemeHandler.bookURL(bookId: 101, ext: "epub"),
            cfi: "",
            prefs: BookPrefs(),
            highlights: [],
            bookmarks: [],
            language: "ja",
            bookId: 101
        )
        let jpOpenMs = Int(Date().timeIntervalSince(openStart) * 1000)
        XCTAssertEqual(jpRes["dir"] as? String, "rtl", "日文竖排 EPUB 必须识别为 rtl 翻页方向")
        let toc = jpRes["toc"] as? [[String: Any]] ?? []
        XCTAssertGreaterThanOrEqual(toc.count, 2, "目录应至少包含两章")
        let movedNext = await controller.stepPage("next")
        XCTAssertTrue(movedNext, "竖排 EPUB 连续翻页应前进")

        // 改字号与版心后仍在有效 CFI 锚点上
        var reflowPrefs = BookPrefs()
        reflowPrefs.font = 125
        reflowPrefs.margin = .wide
        await MainActor.run { controller.setPrefs(reflowPrefs) }
        try await Task.sleep(for: .milliseconds(250))
        let afterReflow = await controller.stepPage("next")
        XCTAssertTrue(afterReflow, "改字号与版心重排后仍应可正常翻页")

        // 2) 打开损坏书应报错且不破坏桥接
        do {
            _ = try await controller.open(
                url: BookSchemeHandler.bookURL(bookId: 103, ext: "epub"),
                cfi: "",
                prefs: BookPrefs(),
                highlights: [],
                bookmarks: [],
                language: "zh",
                bookId: 103
            )
            XCTFail("损坏 EPUB 不应成功打开")
        } catch {
            // 预期抛错
        }

        // 3) 损坏书之后继续打开正常横排中文 EPUB 必须立刻恢复正常
        let zhRes = try await controller.open(
            url: BookSchemeHandler.bookURL(bookId: 102, ext: "epub"),
            cfi: "",
            prefs: BookPrefs(),
            highlights: [],
            bookmarks: [],
            language: "zh",
            bookId: 102
        )
        XCTAssertEqual(zhRes["dir"] as? String, "ltr")
        let zhMoved = await controller.stepPage("next")
        XCTAssertTrue(zhMoved, "损坏书后打开正常横排中文 EPUB 应恢复正常翻页（jpOpenMs=\(jpOpenMs)）")
        await MainActor.run {
            controller.webView?.configuration.userContentController.removeScriptMessageHandler(forName: "readerBridge")
            window.contentView = nil
            window.close()
        }
    }

    // MARK: - 批次 C：离线写入、跨端冲突与 Outbox 幂等

    /// 造一套互不干扰的隔离存储，并把模型接到桩服务上。
    @MainActor
    private func makeBatchCFixture(
        bookId: Int = 501,
        title: String = "批次 C 样书"
    ) async throws -> (root: URL, local: BookLocalStore, outbox: BookOutboxStore, cache: LocalSnapshotCache, shelf: BooksStore, life: ShuxiModel, client: LifeClient) {
        let root = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString, isDirectory: true)
        try FileManager.default.createDirectory(at: root, withIntermediateDirectories: true)
        let local = BookLocalStore(
            root: root.appendingPathComponent("books", isDirectory: true),
            coversDir: root.appendingPathComponent("covers", isDirectory: true),
            pendingURL: root.appendingPathComponent("pending.json")
        )
        let outbox = BookOutboxStore(url: root.appendingPathComponent("outbox.json"))
        let cache = LocalSnapshotCache(directory: root.appendingPathComponent("snapshots", isDirectory: true))
        let shelf = BooksStore(local: local, outbox: outbox)
        shelf.library = [LibraryBook(id: bookId, title: title, fileExtension: "epub")]
        let life = ShuxiModel(books: shelf, snapshotCache: cache)
        let config = URLSessionConfiguration.ephemeral
        config.protocolClasses = [MacBooksStubURLProtocol.self]
        let client = try LifeClient(server: "https://books.test", key: "hk_batch_c", sessionToken: nil, session: URLSession(configuration: config))
        life.client = client
        return (root, local, outbox, cache, shelf, life, client)
    }

    private nonisolated func pending(
        bookId: Int,
        cfi: String,
        seconds: Double,
        at: Date = Date(timeIntervalSince1970: 1_766_000_000),
        chapterTitle: String = "第二章",
        chapterIndex: Int? = 1
    ) -> PendingBookProgress {
        PendingBookProgress(
            bookId: bookId,
            cfi: cfi,
            fraction: 0.35,
            chapterTitle: chapterTitle,
            chapterIndex: chapterIndex,
            pendingSeconds: seconds,
            prefs: nil,
            updatedAt: at,
            client: "mac"
        )
    }

    func testOfflineWriteFlushesOnceOnReconnectAndKeepsNewerPageForNextReport() async throws {
        let f = try await makeBatchCFixture(bookId: 501)
        defer { try? FileManager.default.removeItem(at: f.root) }
        MacBooksStubURLProtocol.reset()

        await MainActor.run {
            // 断网时写的两条：进度只报整秒，划线进 Outbox 等服务恢复。
            f.local.enqueue(self.pending(bookId: 501, cfi: "epubcfi(/6/8!/4/2/1:9)", seconds: 42))
            f.life.enqueueOutbox(.addHighlight(opId: "hl-1", localId: -700, bookId: 501, cfi: "epubcfi(/6/8!/4/2/1:9)", quote: "春 hope", chapterTitle: "第二章", color: "amber"))
            XCTAssertEqual(f.shelf.outboxCount, 1)
        }
        MacBooksStubURLProtocol.conflictNext = false

        await f.life.flushAllOfflineBookData()

        XCTAssertEqual(MacBooksStubURLProtocol.methods, ["POST", "PUT"], "联网补传应先推离线划线，再报进度")
        XCTAssertEqual(MacBooksStubURLProtocol.bodies.last?["session_seconds"] as? Int, 42)
        XCTAssertEqual(MacBooksStubURLProtocol.bodies.last?["client"] as? String, "mac")
        XCTAssertEqual(f.local.pendingProgress()[501], nil, "同一版位置报成功后待报条目应扣掉")
        let synced = await MainActor.run { (outboxCount: f.shelf.outbox.count, mapped: f.life.books.syncedHighlights[-700]) }
        XCTAssertEqual(synced.outboxCount, 0, "离线划线补传成功后应出队列")
        XCTAssertEqual(synced.mapped, 501_001)

        // 再补传一次不能重复写：队列已空，就不该再发任何请求。
        MacBooksStubURLProtocol.reset()
        await f.life.flushAllOfflineBookData()
        XCTAssertEqual(MacBooksStubURLProtocol.methods, [], "空队列重复补传不应再发请求")

        // 报的过程中翻到新页：旧位置扣掉已报的秒数、新位置留在队列里，下次联网接着报。
        // 服务端只认了 42 里的 30 秒，所以队列里还剩 12 秒零头；新页另起一条，合并时秒数相加。
        // 顺序就是现场的样子：先报完旧位置期间翻到新页，新页入队时合并进零头。
        await MainActor.run {
            f.local.enqueue(self.pending(bookId: 501, cfi: "epubcfi(/6/8!/4/2/1:9)", seconds: 42))
            f.local.acknowledge(self.pending(bookId: 501, cfi: "epubcfi(/6/8!/4/2/1:9)", seconds: 42), seconds: 30)
            f.local.enqueue(self.pending(bookId: 501, cfi: "epubcfi(/6/8!/4/2/1:77)", seconds: 60, at: Date(timeIntervalSince1970: 1_766_000_100)))
        }
        let kept = f.local.pendingProgress()[501]
        XCTAssertNotNil(kept, "报完旧位置期间翻到新页，新位置要留着")
        XCTAssertEqual(kept?.cfi, "epubcfi(/6/8!/4/2/1:77)", "队列里是更靠后的那一页，不能被同一章的旧位置判成同页吞掉")
        XCTAssertEqual(kept?.pendingSeconds ?? 0, 72, accuracy: 0.0001, "旧位置没报完的零头要并进新位置，阅读时长不能丢")
    }

    func testProgressConflictDropsRejectedRevisionAndStopsSpinning() async throws {
        let f = try await makeBatchCFixture(bookId: 502, title: "冲突样书")
        defer { try? FileManager.default.removeItem(at: f.root) }
        MacBooksStubURLProtocol.reset()
        MacBooksStubURLProtocol.conflictNext = true
        MacBooksStubURLProtocol.conflictRemoteCFI = "epubcfi(/6/12!/4/2/1:3)"
        await MainActor.run {
            f.local.enqueue(self.pending(bookId: 502, cfi: "epubcfi(/6/8!/4/2/1:9)", seconds: 30))
        }

        await f.life.flushPendingBookProgress()

        XCTAssertEqual(MacBooksStubURLProtocol.methods, ["PUT"], "被退回的那一版不能反复重发")
        XCTAssertEqual(f.local.pendingProgress()[502], nil, "冲突退回后旧位置要出队列，否则每次补传都撞同一次冲突")
        let conflict = await MainActor.run { (id: f.life.books.pendingConflict?.bookId, cfi: f.life.books.pendingConflict?.remote.cfi) }
        XCTAssertEqual(conflict.id, 502)
        XCTAssertEqual(conflict.cfi, "epubcfi(/6/12!/4/2/1:3)")

        // 用户选「留在这台 Mac」：带 force_position 覆盖，时间戳必须比冲突那次更新。
        let chosen = self.pending(
            bookId: 502,
            cfi: "epubcfi(/6/8!/4/2/1:9)",
            seconds: 25,
            at: Date(timeIntervalSince1970: 1_766_000_500)
        )
        MacBooksStubURLProtocol.reset()
        MacBooksStubURLProtocol.conflictNext = false
        await f.life.forceSyncBookProgress(chosen)

        XCTAssertEqual(MacBooksStubURLProtocol.methods, ["PUT"])
        let forceBody = MacBooksStubURLProtocol.bodies[0]
        XCTAssertEqual(forceBody["force_position"] as? Bool, true, "留在这台设备必须带 force_position")
        XCTAssertEqual(forceBody["session_seconds"] as? Int, 25, "阅读时长不能因为选位置而丢掉")
        let stamp = forceBody["client_updated_at"] as? String ?? ""
        XCTAssertGreaterThan(stamp, "2025-12-17T05:28:20.500Z", "覆盖必须用比上次更新的时间戳，否则下次补传还会被判成旧位置")
        let afterForce = await MainActor.run {
            (conflictCleared: f.life.books.pendingConflict == nil, shelfCFI: f.life.books.library.first?.reading.cfi)
        }
        XCTAssertTrue(afterForce.conflictCleared)
        XCTAssertEqual(f.local.pendingProgress()[502], nil)
        XCTAssertEqual(afterForce.shelfCFI, "epubcfi(/6/8!/4/2/1:9)", "选完位置书架要跟着走，下次打开不能被旧摘要拉回")
        let cached = f.cache.load(BookReadingEnvelope.self, for: "book_reading_502")
        XCTAssertEqual(cached?.state.cfi, "epubcfi(/6/8!/4/2/1:9)")

        // 用户选「跳到 iPhone 那边」：本机不再有自己的位置要守。
        await MainActor.run {
            f.local.enqueue(self.pending(bookId: 502, cfi: "epubcfi(/6/8!/4/2/1:9)", seconds: 12))
            f.life.books.pendingConflict = (bookId: 502, remote: BookReadingState())
            f.life.acceptRemoteBookProgress(bookId: 502)
        }
        let afterJump = await MainActor.run { f.life.books.pendingConflict == nil }
        XCTAssertEqual(f.local.pendingProgress()[502], nil)
        XCTAssertTrue(afterJump)
    }

    func testOutboxKeepsOpOnTransientFailureAndDropsItOnGone() async throws {
        let f = try await makeBatchCFixture(bookId: 503, title: "幂等样书")
        defer { try? FileManager.default.removeItem(at: f.root) }
        MacBooksStubURLProtocol.reset()
        MacBooksStubURLProtocol.failNextHighlight = true
        await MainActor.run {
            f.life.enqueueOutbox(.addHighlight(opId: "hl-keep", localId: -801, bookId: 503, cfi: "epubcfi(/6/4!/4/2/1:1)", quote: "留一条", chapterTitle: "第一章", color: "amber"))
        }

        await f.life.flushBookOutbox()
        let keptCount = await MainActor.run { f.shelf.outbox.count }
        XCTAssertEqual(keptCount, 1, "服务中断时原操作要留在队列里，联网后重发")

        // 重发成功：幂等，队列清空且临时编号换成真实服务端编号。
        await f.life.flushBookOutbox()
        let afterRetry = await MainActor.run { (count: f.shelf.outbox.count, mapped: f.life.books.syncedHighlights[-801]) }
        XCTAssertEqual(afterRetry.count, 0)
        XCTAssertEqual(afterRetry.mapped, 501_001)

        // 书签已经被删掉（404）：这条操作没有意义，直接丢弃。
        MacBooksStubURLProtocol.reset()
        MacBooksStubURLProtocol.failNextHighlight = false
        MacBooksStubURLProtocol.goneNext = true
        await MainActor.run {
            f.life.enqueueOutbox(.deleteBookmark(opId: "bm-404", bookId: 503, bookmarkId: 900))
        }
        await f.life.flushBookOutbox()
        let afterGone = await MainActor.run { f.shelf.outbox.count }
        XCTAssertEqual(afterGone, 0, "资源已不存在的操作要丢掉，不能一直重试")
    }

    func testMacReaderCloseReportsProgressAndBannerChoicesMatchSharedState() async throws {
        let f = try await makeBatchCFixture(bookId: 504, title: "关书样书")
        defer { try? FileManager.default.removeItem(at: f.root) }
        MacBooksStubURLProtocol.reset()
        MacBooksStubURLProtocol.conflictNext = false

        let vm = await MainActor.run { () -> MacEPUBReaderViewModel in
            let model = MacEPUBReaderViewModel(book: LibraryBook(id: 504, title: "关书样书", fileExtension: "epub"), localStore: f.local)
            model.opened = true
            model.remoteSettled = true
            model.hasUserNavigated = true
            model.currentCFI = "epubcfi(/6/8!/4/2/1:55)"
            model.currentFraction = 0.61
            model.currentChapterTitle = "第二章"
            model.currentChapterIndex = 1
            return model
        }

        // 关书就是一次退到后台：进度要真报上去，不能只留在离线队列。
        await MainActor.run { vm.finish(life: f.life) }
        for _ in 0..<40 {
            if MacBooksStubURLProtocol.methods.contains("PUT") { break }
            try await Task.sleep(for: .milliseconds(50))
        }
        XCTAssertTrue(MacBooksStubURLProtocol.methods.contains("PUT"), "关书时应把最后一条进度报上去")
        XCTAssertEqual(MacBooksStubURLProtocol.bodies.last?["cfi"] as? String, "epubcfi(/6/8!/4/2/1:55)")
        XCTAssertEqual(MacBooksStubURLProtocol.bodies.last?["client"] as? String, "mac")
        // 关书时补传可能还没跑完：横幅那一段要在补传落定之后才开始，
        // 不然两笔写入的先后是反的，服务端会拿旧的那一笔判冲突。
        for _ in 0..<40 {
            let queued = await MainActor.run { f.local.pendingProgress()[504] }
            if queued == nil { break }
            try await Task.sleep(for: .milliseconds(50))
        }

        // 迟到的远端位置：阅读器横幅与共享冲突状态是同一件事，两边都能选。
        MacBooksStubURLProtocol.reset()
        MacBooksStubURLProtocol.conflictNext = true
        MacBooksStubURLProtocol.conflictRemoteCFI = "epubcfi(/6/16!/4/2/1:7)"
        await MainActor.run {
            // 阅读器里那条横幅来自开书后的远端刷新，和补传被退回时是同一个来源。
            var remote = BookReadingState()
            remote.cfi = "epubcfi(/6/16!/4/2/1:7)"
            remote.fraction = 0.8
            remote.chapterTitle = "第四章"
            remote.currentChapterIndex = 3
            vm.remoteCandidate = remote
            vm.remoteDismissed = false
            f.local.enqueue(self.pending(bookId: 504, cfi: "epubcfi(/6/8!/4/2/1:55)", seconds: 20))
        }
        await f.life.flushPendingBookProgress()
        let conflictCFI = await MainActor.run { f.life.books.pendingConflict?.remote.cfi }
        XCTAssertEqual(conflictCFI, "epubcfi(/6/16!/4/2/1:7)")

        await MainActor.run { vm.jumpToRemote(life: f.life) }
        let banner = await MainActor.run { (candidate: vm.remoteCandidate, dismissed: vm.remoteDismissed, conflictCleared: f.life.books.pendingConflict == nil) }
        XCTAssertNil(banner.candidate)
        XCTAssertEqual(banner.dismissed, true)
        XCTAssertEqual(f.local.pendingProgress()[504], nil, "跳过去以后本机旧位置要清掉，否则下次补传又撞冲突")
        XCTAssertTrue(banner.conflictCleared)

        // 再来一次冲突，这次选「留在这里」。
        MacBooksStubURLProtocol.reset()
        MacBooksStubURLProtocol.conflictNext = true
        await MainActor.run {
            var remote = BookReadingState()
            remote.cfi = "epubcfi(/6/16!/4/2/1:7)"
            remote.fraction = 0.8
            remote.chapterTitle = "第四章"
            remote.currentChapterIndex = 3
            vm.remoteCandidate = remote
            vm.remoteDismissed = false
            f.local.enqueue(self.pending(bookId: 504, cfi: "epubcfi(/6/8!/4/2/1:55)", seconds: 15))
        }
        await f.life.flushPendingBookProgress()
        let hasConflict = await MainActor.run { f.life.books.pendingConflict != nil }
        XCTAssertTrue(hasConflict)

        await MainActor.run { vm.stayHere(life: f.life) }
        for _ in 0..<40 {
            if MacBooksStubURLProtocol.bodies.last?["force_position"] as? Bool == true { break }
            try await Task.sleep(for: .milliseconds(50))
        }
        let diag = await MainActor.run {
            (notice: vm.notice, queued: f.local.pendingProgress()[504], conflict: f.life.books.pendingConflict,
             opened: vm.opened, lifeNotice: f.life.noticeMessage,
             methods: MacBooksStubURLProtocol.methods)
        }
        XCTAssertEqual(diag.methods.last, "PUT")
        XCTAssertEqual(MacBooksStubURLProtocol.bodies.last?["force_position"] as? Bool, true)
        // 回执要等覆盖写真的报成功才出现，不能抢在服务端确认之前就先说「同步上去了」。
        for _ in 0..<40 {
            let shown = await MainActor.run { vm.notice ?? "" }
            if !shown.isEmpty { break }
            try await Task.sleep(for: .milliseconds(50))
        }
        XCTAssertEqual(f.local.pendingProgress()[504], nil, "位置定下后队列要整条清空，不留零秒空条目反复补传")
        let notice = await MainActor.run { vm.notice }
        XCTAssertEqual(notice ?? "", "已把这台 Mac 的位置同步上去")
        XCTAssertEqual(diag.conflict?.bookId, nil, "选完位置后冲突提示要清掉")
        XCTAssertEqual(diag.queued, nil, "选完位置那一刻队列已经清空")
    }

    func testReconnectFlushRegistersBothCallbacksWithoutDroppingEither() async {
        let keyA = UUID()
        let keyB = UUID()
        await MainActor.run {
            BookNetworkMonitor.shared.start(onReconnect: {}, key: keyA)
            BookNetworkMonitor.shared.start(onReconnect: {}, key: keyB)
            // 后注册的不能顶掉先注册的：登录会话与书架加载各自都要在联网那一刻补传。
            XCTAssertEqual(BookNetworkMonitor.shared.registeredReconnectCount(), 2)
        }
    }

    func testSubSecondPositionAndPrefsFlushAndBaseCFIPreservationAcrossOfflineMerges() async throws {
        let f = try await makeBatchCFixture(bookId: 505, title: "基线样书")
        defer { try? FileManager.default.removeItem(at: f.root) }
        MacBooksStubURLProtocol.reset()

        await MainActor.run {
            f.life.books.confirmedBookCFI[505] = "epubcfi(/6/2!/4/2/1:0)"
            // 不足 1 秒的快速翻页与字号调整：必须照常同步，不得被 1 秒门槛挡住。
            var prefs = BookPrefs()
            prefs.font = 115
            let turn1 = PendingBookProgress(
                bookId: 505, cfi: "epubcfi(/6/4!/4/2/1:10)", fraction: 0.25,
                chapterTitle: "第二章", chapterIndex: 1, pendingSeconds: 0.2,
                prefs: prefs, updatedAt: Date(timeIntervalSince1970: 1_766_000_010),
                client: "mac", baseCfi: "epubcfi(/6/2!/4/2/1:0)"
            )
            let turn2 = PendingBookProgress(
                bookId: 505, cfi: "epubcfi(/6/4!/4/2/1:88)", fraction: 0.30,
                chapterTitle: "第二章", chapterIndex: 1, pendingSeconds: 0.3,
                prefs: nil, updatedAt: Date(timeIntervalSince1970: 1_766_000_012),
                client: "mac", baseCfi: "epubcfi(/6/4!/4/2/1:10)"
            )
            f.local.enqueue(turn1)
            f.local.enqueue(turn2)
        }

        let merged = f.local.pendingProgress()[505]
        XCTAssertEqual(merged?.cfi, "epubcfi(/6/4!/4/2/1:88)")
        XCTAssertEqual(merged?.baseCfi, "epubcfi(/6/2!/4/2/1:0)", "多次离线翻页合并必须保留最早的服务端已确认基线")
        XCTAssertEqual(merged?.prefs?.font, 115)

        await f.life.flushPendingBookProgress(only: 505)
        XCTAssertEqual(MacBooksStubURLProtocol.methods, ["PUT"], "不足 1 秒的位置与字号变更也应上报")
        XCTAssertEqual(MacBooksStubURLProtocol.bodies.last?["base_cfi"] as? String, "epubcfi(/6/2!/4/2/1:0)")
        XCTAssertEqual(MacBooksStubURLProtocol.bodies.last?["cfi"] as? String, "epubcfi(/6/4!/4/2/1:88)")
        XCTAssertEqual(f.local.pendingProgress()[505], nil, "上报完成后零秒余项应出队列，不能死循环")
        let confirmed = await MainActor.run { f.life.books.confirmedBookCFI[505] }
        XCTAssertEqual(confirmed, "epubcfi(/6/4!/4/2/1:88)")
    }

    func testConflictResolvePreservesInFlightNewerPageAndJumpWorksFromSharedConflictOnly() async throws {
        let f = try await makeBatchCFixture(bookId: 506, title: "在途翻页样书")
        defer { try? FileManager.default.removeItem(at: f.root) }
        MacBooksStubURLProtocol.reset()

        let oldTurn = self.pending(bookId: 506, cfi: "epubcfi(/6/4!/4/2/1:10)", seconds: 10, at: Date(timeIntervalSince1970: 1_766_000_010))
        let newerTurn = self.pending(bookId: 506, cfi: "epubcfi(/6/6!/4/2/1:20)", seconds: 8, at: Date(timeIntervalSince1970: 1_766_000_020))
        f.local.enqueue(oldTurn)
        f.local.enqueue(newerTurn)

        // 模拟 oldTurn 报上去被服务端判冲突（期间已经产生了 newerTurn）：不能抹掉 newerTurn。
        f.local.resolveConflict(sent: oldTurn, countedSeconds: 10)
        let kept = f.local.pendingProgress()[506]
        XCTAssertEqual(kept?.cfi, "epubcfi(/6/6!/4/2/1:20)", "在途翻到的新页不能被旧冲突删掉")
        XCTAssertEqual(kept?.pendingSeconds ?? 0, 8, accuracy: 0.001, "应只扣除旧请求已计数的秒数")

        // 仅由后台补传触发 life.books.pendingConflict（vm.remoteCandidate 为 nil）时，jumpToRemote 仍能处理并更新基线。
        let vm = await MainActor.run { () -> MacEPUBReaderViewModel in
            let model = MacEPUBReaderViewModel(book: LibraryBook(id: 506, title: "在途翻页样书", fileExtension: "epub"), localStore: f.local)
            var remote = BookReadingState()
            remote.cfi = "epubcfi(/6/10!/4/2/1:5)"
            remote.fraction = 0.72
            remote.chapterTitle = "第五章"
            f.life.books.pendingConflict = (bookId: 506, remote: remote)
            return model
        }
        await MainActor.run { vm.jumpToRemote(life: f.life) }
        let after = await MainActor.run { (conflict: f.life.books.pendingConflict == nil, confirmed: f.life.books.confirmedBookCFI[506]) }
        XCTAssertTrue(after.conflict)
        XCTAssertEqual(after.confirmed, "epubcfi(/6/10!/4/2/1:5)")
        XCTAssertNil(f.local.pendingProgress()[506])

        // Outbox 划线补传携带 op_id，方便服务端追踪与幂等去重。
        MacBooksStubURLProtocol.reset()
        await MainActor.run {
            f.life.enqueueOutbox(.addHighlight(opId: "op-hl-506", localId: -906, bookId: 506, cfi: "epubcfi(/6/10!/4/2/1:5)", quote: "幂等句", chapterTitle: "第五章", color: "mint"))
        }
        await f.life.flushBookOutbox()
        XCTAssertEqual(MacBooksStubURLProtocol.bodies.last?["op_id"] as? String, "op-hl-506")
    }

    // MARK: - 批次 D：PDF（文字+扫描页）、奇数页右翻 CBZ、两话在线漫画与本地导入回归

    func testPDFTextSearchAndScannedPageDetection() async throws {
        let dir = FileManager.default.temporaryDirectory.appendingPathComponent("shuxi-pdf-\(UUID().uuidString)", isDirectory: true)
        try FileManager.default.createDirectory(at: dir, withIntermediateDirectories: true)
        defer { try? FileManager.default.removeItem(at: dir) }

        let pdfURL = dir.appendingPathComponent("sample.pdf")
        try Self.writeTwoPageTestPDF(to: pdfURL)

        let doc = try XCTUnwrap(PDFDocument(url: pdfURL))
        XCTAssertEqual(doc.pageCount, 2)
        XCTAssertEqual(MacPDFHelper.pageFromCFI("pdf:2:摘要"), 2)
        XCTAssertFalse(MacPDFHelper.isLikelyScannedPage(try XCTUnwrap(doc.page(at: 0))), "第 1 页有文字层，不应被判成扫描页")
        XCTAssertTrue(MacPDFHelper.isLikelyScannedPage(try XCTUnwrap(doc.page(at: 1))), "第 2 页无文字层且有图像绘制，应识别为扫描页")

        let hit = await MacPDFHelper.search(url: pdfURL, query: "ShuxiPDFSample", startPage: 0, previous: nil, backward: false)
        XCTAssertEqual(hit?.page, 0, "文字页应能被异步搜索命中")
    }

    func testOddPageRTLCBZSortingPairingAndComicInfo() throws {
        let dir = FileManager.default.temporaryDirectory.appendingPathComponent("shuxi-cbz-\(UUID().uuidString)", isDirectory: true)
        try FileManager.default.createDirectory(at: dir, withIntermediateDirectories: true)
        defer { try? FileManager.default.removeItem(at: dir) }

        let portrait = Self.makeSolidPNG(width: 80, height: 120, r: 220, g: 215, b: 205)
        let wide = Self.makeSolidPNG(width: 200, height: 100, r: 30, g: 30, b: 32)
        let comicXML = Data("""
        <?xml version="1.0" encoding="utf-8"?>
        <ComicInfo><Title>右翻样例</Title><Manga>YesAndRightToLeft</Manga></ComicInfo>
        """.utf8)
        let cbzData = Self.buildStoredZip([
            ("ComicInfo.xml", comicXML),
            ("__MACOSX/page_1.png", portrait),
            ("page_10.png", portrait),
            ("page_1.png", portrait),
            ("page_2.png", portrait),
            ("page_3.png", wide),
            ("page_4.png", portrait),
        ])
        let cbzURL = dir.appendingPathComponent("odd.cbz")
        try cbzData.write(to: cbzURL)

        let arc = try XCTUnwrap(BookEpubStreamArchive.open(fileURL: cbzURL))
        let sorted = MacComicHelper.sortedImageEntries(from: arc.entryList)
        XCTAssertEqual(sorted, ["page_1.png", "page_2.png", "page_3.png", "page_4.png", "page_10.png"], "应过滤 __MACOSX 并按自然数字顺序排页")
        let info = try XCTUnwrap(ComicInfo.load(from: arc))
        XCTAssertTrue(info.isRightToLeft)

        let isWide: (Int) -> Bool = { $0 == 2 } // page_3 为宽图跨页
        XCTAssertEqual(MacComicHelper.pairIndices(page: 0, count: 5, layout: .double, coverSingle: true, isWideSpread: isWide), [0], "封面单页展示")
        XCTAssertEqual(MacComicHelper.pairIndices(page: 1, count: 5, layout: .double, coverSingle: true, isWideSpread: isWide), [1], "下一页是宽图时第 2 页单独展示不硬拼")
        XCTAssertEqual(MacComicHelper.pairIndices(page: 2, count: 5, layout: .double, coverSingle: true, isWideSpread: isWide), [2], "宽图跨页独占一屏")
        XCTAssertEqual(MacComicHelper.pairIndices(page: 3, count: 5, layout: .double, coverSingle: true, isWideSpread: isWide), [3, 4], "后续两页正常双页对开")
    }

    func testOnlineMangaTwoChaptersOfflineCacheProgressOutboxAndAccountIsolation() async throws {
        let rootA = FileManager.default.temporaryDirectory.appendingPathComponent("shuxi-manga-a-\(UUID().uuidString)", isDirectory: true)
        let rootB = FileManager.default.temporaryDirectory.appendingPathComponent("shuxi-manga-b-\(UUID().uuidString)", isDirectory: true)
        defer {
            try? FileManager.default.removeItem(at: rootA)
            try? FileManager.default.removeItem(at: rootB)
        }
        MacBooksStubURLProtocol.reset()
        MacBooksStubURLProtocol.mangaPagePNG = Self.makeSolidPNG(width: 90, height: 130, r: 240, g: 236, b: 228)

        let cfg = URLSessionConfiguration.ephemeral
        cfg.protocolClasses = [MacBooksStubURLProtocol.self]
        let client = try LifeClient(server: "http://127.0.0.1:18899", key: "k", sessionToken: nil, session: URLSession(configuration: cfg))

        let storeA = await MainActor.run { MangaNativeStore(root: rootA) }
        let storeB = await MainActor.run { MangaNativeStore(root: rootB) }
        let manga = MangaTitle(id: 901, title: "两话样例漫画", lang: "copy")

        let chapters = try await storeA.fetchChapters(client: client, bookId: 901)
        XCTAssertEqual(chapters.count, 2)
        let cnt1 = try await storeA.fetchPageCount(client: client, bookId: 901, chapterId: chapters[0].id)
        XCTAssertEqual(cnt1, 2)

        // 离线缓存第 1 话，断网（client == nil）仍可读出图片字节。
        await MainActor.run { storeA.startDownload(book: manga, chapter: chapters[0], client: client, silent: true) }
        for _ in 0..<60 {
            let done = await MainActor.run { storeA.isChapterDownloaded(bookId: 901, chapterId: chapters[0].id) }
            if done { break }
            try await Task.sleep(for: .milliseconds(50))
        }
        let downloadedA = await MainActor.run { storeA.isChapterDownloaded(bookId: 901, chapterId: chapters[0].id) }
        let downloadedB = await MainActor.run { storeB.isChapterDownloaded(bookId: 901, chapterId: chapters[0].id) }
        XCTAssertTrue(downloadedA, "账号 A 应完成第 1 话离线下载")
        XCTAssertFalse(downloadedB, "账号 B 的独立 MangaNativeStore 不得串见账号 A 的离线章节")

        let offlineBytes = try await storeA.loadPageData(client: nil, bookId: 901, chapterId: chapters[0].id, pageIndex: 0)
        XCTAssertFalse(offlineBytes.isEmpty, "已缓存章节断网后应直接从磁盘读取页面")

        // 断网写第 2 话进度与书签 -> 恢复联网后排空到 POST /api/books/manga/shelf/901。
        MacBooksStubURLProtocol.reset()
        await MainActor.run {
            storeA.saveProgress(book: manga, chapter: chapters[1], page: 1, count: 2, client: nil)
            _ = storeA.toggleBookmark(book: manga, chapter: chapters[1], page: 1, count: 2, client: nil)
        }
        XCTAssertEqual(MacBooksStubURLProtocol.methods, [], "离线写进度/书签不应发网络请求")
        await storeA.flushOutbox(client: client)
        XCTAssertEqual(MacBooksStubURLProtocol.methods, ["POST", "POST"], "联网后应顺序补传漫画进度与书签")
        let actions = MacBooksStubURLProtocol.bodies.compactMap { $0["action"] as? String }
        XCTAssertEqual(actions, ["read", "mark"])
    }

    func testLocalImportStaysLocalUntilExplicitCloudSync() async throws {
        let f = try await makeBatchCFixture(bookId: 507, title: "已有书")
        defer { try? FileManager.default.removeItem(at: f.root) }
        MacBooksStubURLProtocol.reset()

        let samplePDF = f.root.appendingPathComponent("local-note.pdf")
        try Self.writeTwoPageTestPDF(to: samplePDF)

        let imported = try await f.life.importBookToLocal(samplePDF)
        XCTAssertLessThan(imported.id, 0, "先存本机的书应使用负编号，不抢云端 ID")
        XCTAssertEqual(MacBooksStubURLProtocol.methods, [], "本地导入默认不应自动上传云端")
        XCTAssertTrue(f.local.isDownloaded(bookId: imported.id, ext: "pdf"))

        await f.life.syncLocalBookToCloud(imported)
        let queuedCount = await MainActor.run { f.shelf.outbox.count }
        XCTAssertEqual(queuedCount, 1, "用户点同步后才把本机书加入上传 Outbox")
    }

    // MARK: - 批次 E：原生听读跨章续播、离线全局笔记回跳与问小夏共读回归

    func testNativeTTSPlayerCrossChapterPlaybackWithLocalTestAudio() async throws {
        let f = try await makeBatchCFixture(bookId: 508, title: "听读样书")
        defer { try? FileManager.default.removeItem(at: f.root) }
        MacBooksStubURLProtocol.reset()

        let wav = Self.makeSilentTestWAV(durationSeconds: 0.12)
        let player = await MainActor.run { f.life.books.ttsPlayer }
        var book = LibraryBook(id: 508, title: "听读样书", fileExtension: "epub")
        book.language = "ja"

        var seenChapters: [Int] = []
        await MainActor.run {
            player.customChapterLoader = { _, chapterIndex in
                guard chapterIndex == 0 || chapterIndex == 1 else { return nil }
                return (
                    title: "第 \(chapterIndex + 1) 章",
                    sentences: [ReaderTTSSentence(id: 0, pIdx: 0, start: 0, end: 6, text: "第\(chapterIndex + 1)章测试句。", visible: true)],
                    totalChapters: 2
                )
            }
            player.customAudioProvider = { _, _, _, _, _ in wav }
            player.onProgressAdvanced = { ch, _ in seenChapters.append(ch) }
        }

        let started = await player.start(book: book, chapterIndex: 0, life: f.life)
        XCTAssertTrue(started, "本地测试音频应能立即起播")

        // 等待第 0 章播完并自动跨章到第 1 章。
        for _ in 0..<50 {
            let curCh = await MainActor.run { player.activeChapterIndex }
            if curCh == 1 { break }
            try await Task.sleep(for: .milliseconds(60))
        }
        let state = await MainActor.run { (active: player.isActive, ch: player.activeChapterIndex, title: player.activeChapterTitle) }
        XCTAssertTrue(state.active)
        XCTAssertEqual(state.ch, 1, "听读播完章末句子后应自动跨入下一章")
        XCTAssertEqual(state.title, "第 2 章")
        XCTAssertTrue(seenChapters.contains(0) && seenChapters.contains(1))

        await MainActor.run {
            player.pause()
            XCTAssertFalse(player.isPlaying)
            player.stop()
            XCTAssertFalse(player.isActive)
            player.customAudioProvider = nil
            player.customChapterLoader = nil
            player.onProgressAdvanced = nil
        }
    }

    func testGlobalNotesOfflineFilterAndExactJumpCFIHandoff() async throws {
        let f = try await makeBatchCFixture(bookId: 509, title: "笔记样书")
        defer { try? FileManager.default.removeItem(at: f.root) }

        let targetCFI = "epubcfi(/6/6!/4/2,/1:0,/1:12)"
        let env = BookReadingEnvelope(
            book: nil,
            state: BookReadingState(),
            highlights: [
                BookHighlight(id: 9001, cfi: targetCFI, quote: "静かな夜に遠くの鐘が鳴る", note: "伏笔标记", chapterTitle: "第三章", color: "mint"),
                BookHighlight(id: 9002, cfi: "epubcfi(/6/2!/4/2,/1:0,/1:4)", quote: "无关句子", note: "", chapterTitle: "第一章", color: "amber"),
            ]
        )
        let data = try JSONEncoder().encode(env)
        let cacheKey = await MainActor.run { ShuxiModel.bookReadingCacheKey(509) }
        f.cache.save(data, for: cacheKey)

        let filtered = await MainActor.run { f.life.cachedGlobalNotes(query: "伏笔", bookId: 509, color: "mint") }
        XCTAssertEqual(filtered.count, 1)
        XCTAssertEqual(filtered.first?.cfi, targetCFI)

        await MainActor.run { f.life.openBook(id: 509, jumpToCFI: targetCFI) }
        let consumedFirst = await MainActor.run { f.life.consumePendingJump(for: 509) }
        let consumedSecond = await MainActor.run { f.life.consumePendingJump(for: 509) }
        XCTAssertEqual(consumedFirst, targetCFI, "从笔记点开书应带入精确原文 CFI")
        XCTAssertNil(consumedSecond, "消费一次后必须清空，避免下次重开反复跳回旧笔记")
    }

    func testCoReadingChatResolvesMainThreadAndStreamsBookContext() async throws {
        MacBooksStubURLProtocol.reset()
        let cfg = URLSessionConfiguration.ephemeral
        cfg.protocolClasses = [MacBooksStubURLProtocol.self]
        let client = try LifeClient(server: "http://127.0.0.1:18899", key: "k", sessionToken: nil, session: URLSession(configuration: cfg))

        let chat = await MainActor.run { MacCoReadingChat() }
        await MainActor.run {
            chat.bind(client: client, prefill: "这段怎么理解？") { true }
        }
        await chat.refresh()
        let resolvedID = await MainActor.run { chat.threadID }
        XCTAssertEqual(resolvedID, 42, "应准确解析箱庭主对话线程")

        let task = await MainActor.run {
            chat.send(bookID: 508, title: "听读样书", chapter: "第二章", quote: "静かな夜に遠くの鐘が鳴る")
        }
        await task?.value

        let result = await MainActor.run { (msgs: chat.messages, err: chat.streamError) }
        XCTAssertNil(result.err)
        XCTAssertTrue(result.msgs.contains { $0.role == "assistant" && $0.plainText.contains("已读范围内") })
        let sentBody = MacBooksStubURLProtocol.bodies.last
        let scope = sentBody?["scope"] as? [String: Any]
        let focus = sentBody?["focus"] as? [String: Any]
        XCTAssertEqual(scope?["area"] as? String, "books")
        XCTAssertEqual(scope?["object"] as? String, "508")
        XCTAssertEqual(focus?["subtitle"] as? String, "第二章")
    }

    // MARK: - 批次 F：深链交接（shuxi://books、shuxi://manga、shuxi://shelf）

    func testDeepLinkHandoffSupportsBookCFIJumpMangaAndShelf() async throws {
        let f = try await makeBatchCFixture(bookId: 510, title: "交接样书")
        defer { try? FileManager.default.removeItem(at: f.root) }

        let bookURL = try XCTUnwrap(URL(string: "shuxi://books/510?cfi=epubcfi(/6/6!/4/2/1:18)"))
        await MainActor.run { f.life.handleDeepLink(bookURL) }
        let afterBook = await MainActor.run { (active: f.life.books.activeReader?.id, jump: f.life.consumePendingJump(for: 510)) }
        XCTAssertEqual(afterBook.active, 510)
        XCTAssertEqual(afterBook.jump, "epubcfi(/6/6!/4/2/1:18)")

        let mangaURL = try XCTUnwrap(URL(string: "shuxi://manga/901"))
        await MainActor.run { f.life.handleDeepLink(mangaURL) }
        let afterManga = await MainActor.run { (id: f.life.books.activeReader?.id, ext: f.life.books.activeReader?.localExt) }
        XCTAssertEqual(afterManga.id, -901)
        XCTAssertEqual(afterManga.ext, "manga")

        let shelfURL = try XCTUnwrap(URL(string: "shuxi://shelf"))
        await MainActor.run { f.life.handleDeepLink(shelfURL) }
        let afterShelf = await MainActor.run { f.life.books.activeReader }
        XCTAssertNil(afterShelf)
    }

    // MARK: - 批次 G：本次 UX 升级回归（本地负 ID 分流、横排翻页、时长显示、TTS 暂停解卡）

    func testLocalNegativeIdEpubIsNotMisclassifiedAsOnlineManga() {
        let localEpub = LibraryBook(id: -42, title: "本地导入小说", fileExtension: "epub")
        XCTAssertFalse(localEpub.isOnlineManga)
        XCTAssertFalse(localEpub.isComicFile)
        XCTAssertTrue(localEpub.openableInReader)

        let localPdf = LibraryBook(id: -43, title: "本地导入文档", fileExtension: "pdf")
        XCTAssertFalse(localPdf.isOnlineManga)
        XCTAssertFalse(localPdf.isComicFile)
        XCTAssertTrue(localPdf.isPDFFile)

        let onlineManga = LibraryBook(id: -901, title: "在线漫画", fileExtension: "manga")
        XCTAssertTrue(onlineManga.isOnlineManga)
        XCTAssertTrue(onlineManga.isComicFile)
    }

    @MainActor
    func testHorizontalOverrideRestoresLTRTurnDirectionOnRTLBook() {
        let root = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString, isDirectory: true)
        let store = BookLocalStore(
            root: root.appendingPathComponent("books", isDirectory: true),
            coversDir: root.appendingPathComponent("covers", isDirectory: true),
            pendingURL: root.appendingPathComponent("pending.json")
        )
        let controller = MacFoliateReaderController(store: store)
        controller.bookDir = "rtl"

        var autoPrefs = BookPrefs()
        autoPrefs.turnMode = .book
        autoPrefs.writingMode = .auto
        XCTAssertEqual(controller.turnDirection(towardLeft: true, prefs: autoPrefs), "next")
        XCTAssertEqual(controller.turnDirection(towardLeft: false, prefs: autoPrefs), "prev")

        var horizontalPrefs = BookPrefs()
        horizontalPrefs.turnMode = .book
        horizontalPrefs.writingMode = .horizontal
        XCTAssertEqual(controller.turnDirection(towardLeft: true, prefs: horizontalPrefs), "prev")
        XCTAssertEqual(controller.turnDirection(towardLeft: false, prefs: horizontalPrefs), "next")
    }

    func testReadingDurationFormattingHandlesSubHourAndMultiHourValues() {
        XCTAssertEqual(MacReadingHeatmapData.formatDuration(0), "0 分钟")
        XCTAssertEqual(MacReadingHeatmapData.formatDuration(35 * 60), "35 分钟")
        XCTAssertEqual(MacReadingHeatmapData.formatDuration(5400), "1.5 小时")
    }

    @MainActor
    func testMacTTSPauseAlwaysClearsBufferingState() {
        let player = BookTTSPlayer()
        player.isBuffering = true
        player.isPlaying = true
        player.pause()
        XCTAssertFalse(player.isBuffering)
        XCTAssertFalse(player.isPlaying)
    }

    // MARK: - 最小真 EPUB3 构造器（无压缩 STORED ZIP，供隔离测试使用）

    private static func makeMinimalEpub(title: String, lang: String, vertical: Bool) -> Data {
        let dirAttr = vertical ? " page-progression-direction=\"rtl\"" : ""
        let bodyStyle = vertical
            ? "html, body { writing-mode: vertical-rl; -webkit-writing-mode: vertical-rl; font-family: serif; }"
            : "html, body { writing-mode: horizontal-tb; font-family: serif; }"
        let para1 = vertical
            ? "<p><ruby>桜<rt>さくら</rt></ruby>の花びらが暗い水面に一枚落ちた。静かな夜に遠くの鐘が鳴る。遠慮はいらないと彼女は笑った。</p>"
            : "<p>这是一段用于书箱 Mac 端批次 B 验收的横排中文正文，用来验证分页、重排、目录、搜索与原文锚点恢复。</p>"
        let para2 = vertical
            ? "<p>第二章の始まり。夜の風が頁をめくる。<ruby>書箱<rt>しょばこ</rt></ruby>の記憶は途切れない。</p>"
            : "<p>第二章开始。调整字号、版心和窗口宽度后，仍应落在原文附近而不是屏幕页码。</p>"
        let ch1Body = (0..<80).map { "<p id=\"p\($0)\">第\($0 + 1)段：" + para1.dropFirst(3) }.joined(separator: "\n")
        let ch2Body = (0..<60).map { "<p id=\"q\($0)\">续\($0 + 1)段：" + para2.dropFirst(3) }.joined(separator: "\n")

        let files: [(String, Data)] = [
            ("mimetype", Data("application/epub+zip".utf8)),
            ("META-INF/container.xml", Data("""
            <?xml version="1.0" encoding="UTF-8"?>
            <container version="1.0" xmlns="urn:oasis:names:tc:opendocument:xmlns:container">
              <rootfiles>
                <rootfile full-path="OEBPS/content.opf" media-type="application/oebps-package+xml"/>
              </rootfiles>
            </container>
            """.utf8)),
            ("OEBPS/content.opf", Data("""
            <?xml version="1.0" encoding="UTF-8"?>
            <package xmlns="http://www.idpf.org/2007/opf" version="3.0" unique-identifier="uid">
              <metadata xmlns:dc="http://purl.org/dc/elements/1.1/">
                <dc:identifier id="uid">urn:uuid:shuxi-test-\(lang)</dc:identifier>
                <dc:title>\(title)</dc:title>
                <dc:language>\(lang)</dc:language>
                <meta property="dcterms:modified">2026-12-15T00:00:00Z</meta>
              </metadata>
              <manifest>
                <item id="nav" href="nav.xhtml" media-type="application/xhtml+xml" properties="nav"/>
                <item id="ch1" href="ch1.xhtml" media-type="application/xhtml+xml"/>
                <item id="ch2" href="ch2.xhtml" media-type="application/xhtml+xml"/>
              </manifest>
              <spine\(dirAttr)>
                <itemref idref="ch1"/>
                <itemref idref="ch2"/>
              </spine>
            </package>
            """.utf8)),
            ("OEBPS/nav.xhtml", Data("""
            <?xml version="1.0" encoding="UTF-8"?>
            <html xmlns="http://www.w3.org/1999/xhtml" xmlns:epub="http://www.idpf.org/2007/ops">
            <head><title>目录</title></head>
            <body>
              <nav epub:type="toc"><ol>
                <li><a href="ch1.xhtml">第一章</a></li>
                <li><a href="ch2.xhtml">第二章</a></li>
              </ol></nav>
            </body>
            </html>
            """.utf8)),
            ("OEBPS/ch1.xhtml", Data("""
            <?xml version="1.0" encoding="UTF-8"?>
            <html xmlns="http://www.w3.org/1999/xhtml" lang="\(lang)">
            <head><title>第一章</title><style>\(bodyStyle)</style></head>
            <body><h1>第一章</h1>\(ch1Body)</body>
            </html>
            """.utf8)),
            ("OEBPS/ch2.xhtml", Data("""
            <?xml version="1.0" encoding="UTF-8"?>
            <html xmlns="http://www.w3.org/1999/xhtml" lang="\(lang)">
            <head><title>第二章</title><style>\(bodyStyle)</style></head>
            <body><h1>第二章</h1>\(ch2Body)</body>
            </html>
            """.utf8)),
        ]
        return buildStoredZip(files)
    }

    func testStage1SeriesGroupingAndShelfFilteringAndSort() {
        var v1 = LibraryBook(id: 901, title: "安达与岛村 1", authors: "入间人间", fileExtension: "epub")
        v1.series = LibraryBook.Series(key: "adachi", title: "安达与岛村", volume: 1)
        v1.readingStatus = "finished"
        v1.shelfTags = ["轻小说", "日语"]
        v1.reading.fraction = 1.0
        v1.reading.lastReadAt = "2026-12-10T10:00:00Z"

        var v2 = LibraryBook(id: 902, title: "安达与岛村 2", authors: "入间人间", fileExtension: "epub")
        v2.series = LibraryBook.Series(key: "adachi", title: "安达与岛村", volume: 2)
        v2.readingStatus = "reading"
        v2.shelfTags = ["轻小说"]
        v2.reading.fraction = 0.42
        v2.reading.lastReadAt = "2026-12-14T20:00:00Z"

        var comic = LibraryBook(id: -88, title: "迷宫饭", authors: "漫画", fileExtension: "manga", readable: false)
        comic.readingStatus = "reading"
        comic.reading.fraction = 0.65
        comic.reading.lastReadAt = "2026-12-13T12:00:00Z"

        var solo = LibraryBook(id: 903, title: "雪国", authors: "川端康成", fileExtension: "epub")
        solo.readingStatus = "want"
        solo.shelfTags = ["文学"]
        solo.reading.fraction = 0.0
        solo.createdAt = "2026-12-15T01:00:00Z"

        let all = [v1, v2, comic, solo]
        let groups = BookShelfGroups(all)
        XCTAssertEqual(groups.rows.count, 3, "同系列两卷应折叠为 1 个合集，加上漫画与单本共 3 项")
        XCTAssertEqual(groups.volumes["adachi"]?.map(\.id), [901, 902], "合集内卷目按 sortKey 升序排列")

        let tags = MacShelfFiltering.collectTags(from: all)
        XCTAssertEqual(tags, ["轻小说", "日语", "文学"])

        let comicsOnly = MacShelfFiltering.filterAndSort(
            books: all, media: .comics, status: .all, tag: "", downloadedOnly: false,
            query: "", sort: .recent, isOfflineAvailable: { _ in false }
        )
        XCTAssertEqual(comicsOnly.map(\.id), [-88])

        let audioOnly = MacShelfFiltering.filterAndSort(
            books: all, media: .audio, status: .all, tag: "", downloadedOnly: false,
            query: "", sort: .progress, isOfflineAvailable: { _ in true }
        )
        XCTAssertEqual(audioOnly.map(\.id), [901, 902, 903], "可听筛选应排除漫画并按进度降序排列")

        let taggedReading = MacShelfFiltering.filterAndSort(
            books: all, media: .all, status: .reading, tag: "轻小说", downloadedOnly: true,
            query: "", sort: .recent, isOfflineAvailable: { $0.id == 902 }
        )
        XCTAssertEqual(taggedReading.map(\.id), [902])
    }

    func testStage1ReadingHeatmapDataComputesLevelsAndSummary() {
        let cal = Calendar.current
        let ref = cal.date(from: DateComponents(year: 2026, month: 12, day: 15, hour: 12))!
        let fmt = DateFormatter()
        fmt.locale = Locale(identifier: "en_US_POSIX")
        fmt.timeZone = cal.timeZone
        fmt.dateFormat = "yyyy-MM-dd"

        let d0 = fmt.string(from: ref)
        let d1 = fmt.string(from: cal.date(byAdding: .day, value: -1, to: ref)!)
        let d2 = fmt.string(from: cal.date(byAdding: .day, value: -10, to: ref)!)

        let daily: [BookReadingStats.DailyPoint] = [
            .init(day: d0, seconds: 3600), // 60 min (peak)
            .init(day: d1, seconds: 600),  // 10 min
            .init(day: d2, seconds: 90),   // 2 min
        ]
        let heat = MacReadingHeatmapData.from(daily: daily, referenceDate: ref)
        XCTAssertEqual(heat.activeDaysCount, 3)
        XCTAssertEqual(heat.peakDay?.day, d0)
        XCTAssertEqual(heat.peakDay?.minutes, 60)
        XCTAssertGreaterThanOrEqual(heat.weeks.count, 52)
        XCTAssertEqual(heat.heatLevel(for: 0), 0)
        XCTAssertEqual(heat.heatLevel(for: 60), 4)
        XCTAssertTrue((1...3).contains(heat.heatLevel(for: 10)))
        XCTAssertEqual(heat.monthlyMinutes.count, 12)
    }

    func testStage2DramaScriptSpeakerVoiceResolutionAndCastOverride() async {
        await MainActor.run {
            let player = BookTTSPlayer()
            player.selectedModel = "s3-pro-free"
            player.selectedVoice = "narrator_default"
            player.multiVoice = true
            player.dualVoice = true

            let s0 = ReaderTTSSentence(id: 0, pIdx: 0, start: 0, end: 8, text: "夜風が吹いた。", isDialogue: false, visible: true)
            let s1 = ReaderTTSSentence(id: 1, pIdx: 1, start: 0, end: 10, text: "「しまむら、起きてる？」", isDialogue: true, visible: true)
            let s2 = ReaderTTSSentence(id: 2, pIdx: 2, start: 0, end: 10, text: "もう少し話していたい。", isDialogue: false, visible: true)

            let env = BookTTSScriptEnvelope(
                speakers: [
                    BookTTSSpeakerInfo(name: "安達", gender: "female", trait: "冷静微涩", voiceId: "voice_adachi", lineCount: 2),
                ],
                assignments: ["0": "旁白", "1": "安達", "2": "安達"],
                styleCaptions: ["1": "soft hesitant whisper"],
                cast: ["安達": "voice_adachi_cast"]
            )
            player.applyScriptEnvelope(env)

            XCTAssertEqual(player.speakerName(for: s0), "旁白")
            XCTAssertEqual(player.speakerName(for: s1), "安達")
            XCTAssertEqual(player.speakerName(for: s2), "安達", "非引号句子若分配了角色应识别为该角色心声")
            XCTAssertEqual(player.resolvedVoiceForSentence(s1, lang: "ja", model: "s3-pro-free"), "voice_adachi_cast")
            XCTAssertEqual(player.resolvedVoiceForSentence(s0, lang: "ja", model: "s3-pro-free"), "narrator_default")
            XCTAssertEqual(player.sentenceStyleCaptions[1], "soft hesitant whisper")

            // 关闭多角色时退回双声线
            player.multiVoice = false
            player.dialogueVoice = "voice_dual_dialogue"
            XCTAssertEqual(player.speakerName(for: s1), "对白")
            XCTAssertEqual(player.resolvedVoiceForSentence(s1, lang: "ja", model: "s3-pro-free"), "voice_dual_dialogue")
        }
    }

    func testStage2SlowReplaySentenceLoopSleepAndFishVoiceURLParsing() async throws {
        XCTAssertEqual(
            ShuxiModel.extractFishVoiceID("https://fish.audio/m/7f92f8afb8ec43bf81429cc1c9199cb1/"),
            "7f92f8afb8ec43bf81429cc1c9199cb1"
        )
        XCTAssertEqual(
            ShuxiModel.extractFishVoiceID("  7F92F8AFB8EC43BF81429CC1C9199CB1  "),
            "7f92f8afb8ec43bf81429cc1c9199cb1"
        )

        let f = try await makeBatchCFixture(bookId: 912, title: "广播剧测试样本")
        defer { try? FileManager.default.removeItem(at: f.root) }

        let wav = Self.makeSilentTestWAV(durationSeconds: 0.08)
        let player = await MainActor.run { f.life.books.ttsPlayer }
        var synthCalls = 0

        await MainActor.run {
            player.playbackRate = 1.25
            player.customChapterLoader = { _, idx in
                if idx == 0 {
                    return (
                        "第一章",
                        [ReaderTTSSentence(id: 0, pIdx: 0, start: 0, end: 4, text: "第一句。", visible: true)],
                        2
                    )
                }
                return (
                    "第二章",
                    [ReaderTTSSentence(id: 0, pIdx: 0, start: 0, end: 4, text: "第二章首句。", visible: true)],
                    2
                )
            }
            player.customAudioProvider = { _, _, _, _, _ in
                synthCalls += 1
                return wav
            }
        }

        let book = LibraryBook(id: 912, title: "广播剧测试样本", fileExtension: "epub")
        let started = await player.start(book: book, chapterIndex: 0, life: f.life, openStage: true)
        XCTAssertTrue(started)

        await MainActor.run {
            XCTAssertTrue(player.isDramaStagePresented)
            // 开启「本章读完停止」与慢听 0.8×
            player.toggleSleepAtChapterEnd()
            player.replayCurrentSentence(slow: true)
            XCTAssertEqual(player.effectiveRate, 0.8, accuracy: 0.001)
            XCTAssertEqual(player.playbackRate, 1.25, accuracy: 0.001, "慢听不能篡改永久语速设置")
        }

        // 等本章播放完：由于开启了 sleepAtChapterEnd，必须停留在第 0 章并暂停，不能切到第 1 章。
        for _ in 0..<40 {
            let paused = await MainActor.run { !player.isPlaying }
            if paused { break }
            try await Task.sleep(for: .milliseconds(40))
        }
        let endState = await MainActor.run { (ch: player.activeChapterIndex, playing: player.isPlaying, sleep: player.sleepAtChapterEnd) }
        XCTAssertEqual(endState.ch, 0, "本章读完停止生效时不应自动切到下一章")
        XCTAssertFalse(endState.playing)
        XCTAssertFalse(endState.sleep)

        // 发音词典变动时清理音频缓存并触发重新合成
        let callsBefore = synthCalls
        await MainActor.run {
            player.resume()
            player.onPronunciationDictionaryChanged()
        }
        try await Task.sleep(for: .milliseconds(160))
        XCTAssertGreaterThan(synthCalls, callsBefore, "修改纠音词典后必须失效缓存重新合成")
        await MainActor.run { player.stop() }
    }

    func testStage3ReaderPaperThemeFuriganaPrefsAndNextSeriesVolume() async {
        XCTAssertEqual(MacReaderPaperTheme.preferredScheme(for: .paper), .light)
        XCTAssertEqual(MacReaderPaperTheme.preferredScheme(for: .sepia), .light)
        XCTAssertEqual(MacReaderPaperTheme.preferredScheme(for: .night), .dark)
        XCTAssertNil(MacReaderPaperTheme.preferredScheme(for: .auto))

        var prefs = BookPrefs()
        prefs.furiganaMode = .all
        prefs.furiganaStyle = .subtle
        prefs.aidMode = .off
        let obj = prefs.jsonObject
        XCTAssertEqual(obj["furiganaMode"] as? String, "all")
        XCTAssertEqual(obj["furiganaStyle"] as? String, "subtle")
        XCTAssertEqual(obj["aidMode"] as? String, "off")

        await MainActor.run {
            let model = ShuxiModel()
            var v1 = LibraryBook(id: 951, title: "物語 1", fileExtension: "epub")
            v1.series = LibraryBook.Series(key: "mono", title: "物語", volume: 1)
            var v2 = LibraryBook(id: 952, title: "物語 2", fileExtension: "epub")
            v2.series = LibraryBook.Series(key: "mono", title: "物語", volume: 2)
            model.books.library = [v1, v2]

            XCTAssertEqual(model.nextSeriesVolume(after: v1)?.id, 952, "读完第 1 卷应无缝推荐第 2 卷")
            XCTAssertNil(model.nextSeriesVolume(after: v2), "已是最终卷时不应误推下一卷")
        }
    }

    func testStage3ComicBubbleOCRRecognizesRenderedTextAndSystemDictionarySafety() async {
        XCTAssertNil(MacSystemDictionary.lookup("   "))

        // 验证日漫气泡阅读顺序（先上后下，同行先右后左）
        let ordered = MacComicBubbleOCR.sortReadingOrder([
            MacComicBubbleHit(text: "左下", confidence: 0.9, boundingBox: CGRect(x: 0.1, y: 0.2, width: 0.2, height: 0.1)),
            MacComicBubbleHit(text: "左上", confidence: 0.9, boundingBox: CGRect(x: 0.1, y: 0.7, width: 0.2, height: 0.1)),
            MacComicBubbleHit(text: "右上", confidence: 0.9, boundingBox: CGRect(x: 0.7, y: 0.7, width: 0.2, height: 0.1)),
        ])
        XCTAssertEqual(ordered.map(\.text), ["右上", "左上", "左下"])

        // 使用显式位图绘制清晰白底黑字样本并走 CPU 模式验证 Vision OCR 闭环
        let w = 480, h = 160
        let rep = NSBitmapImageRep(
            bitmapDataPlanes: nil, pixelsWide: w, pixelsHigh: h,
            bitsPerSample: 8, samplesPerPixel: 4, hasAlpha: true, isPlanar: false,
            colorSpaceName: .deviceRGB, bytesPerRow: 0, bitsPerPixel: 0
        )!
        NSGraphicsContext.saveGraphicsState()
        NSGraphicsContext.current = NSGraphicsContext(bitmapImageRep: rep)
        NSColor.white.setFill()
        NSRect(x: 0, y: 0, width: w, height: h).fill()
        let attrs: [NSAttributedString.Key: Any] = [
            .font: NSFont.boldSystemFont(ofSize: 48),
            .foregroundColor: NSColor.black,
        ]
        ("SHUXI COMIC" as NSString).draw(at: NSPoint(x: 44, y: 50), withAttributes: attrs)
        NSGraphicsContext.restoreGraphicsState()
        let img = NSImage(size: NSSize(width: w, height: h))
        img.addRepresentation(rep)

        let hits = await MacComicBubbleOCR.recognize(image: img, languageHint: "en-US", forceCPU: true)
        XCTAssertFalse(hits.isEmpty, "Vision OCR CPU 路径应识别出清晰渲染的漫画气泡文字")
        XCTAssertTrue(
            hits.contains(where: { $0.text.uppercased().contains("SHUXI") || $0.text.uppercased().contains("COMIC") }),
            "识别文本应包含原词，实际结果：\(hits.map(\.text))"
        )
    }

    private static func writeTwoPageTestPDF(to url: URL) throws {
        var box = CGRect(x: 0, y: 0, width: 320, height: 420)
        guard let ctx = CGContext(url as CFURL, mediaBox: &box, nil) else {
            throw NSError(domain: "ShuxiMacTests", code: 1)
        }
        // Page 1: real selectable text layer
        ctx.beginPDFPage(nil)
        let nsCtx = NSGraphicsContext(cgContext: ctx, flipped: false)
        NSGraphicsContext.saveGraphicsState()
        NSGraphicsContext.current = nsCtx
        let attrs: [NSAttributedString.Key: Any] = [
            .font: NSFont.systemFont(ofSize: 18),
            .foregroundColor: NSColor.black,
        ]
        ("ShuxiPDFSample 第一章 正文" as NSString).draw(at: NSPoint(x: 32, y: 340), withAttributes: attrs)
        NSGraphicsContext.restoreGraphicsState()
        ctx.endPDFPage()

        // Page 2: pure graphic (no text layer) -> simulates scanned PDF page
        ctx.beginPDFPage(nil)
        ctx.setFillColor(red: 0.15, green: 0.15, blue: 0.15, alpha: 1)
        ctx.fill(CGRect(x: 40, y: 80, width: 240, height: 260))
        ctx.endPDFPage()
        ctx.closePDF()
    }

    private static func makeSilentTestWAV(durationSeconds: Double, sampleRate: Int = 8000) -> Data {
        let numSamples = max(160, Int((Double(sampleRate) * durationSeconds).rounded()))
        let dataSize = UInt32(numSamples * 2)
        var d = Data()
        func le16(_ v: UInt16) { d.append(UInt8(v & 0xFF)); d.append(UInt8((v >> 8) & 0xFF)) }
        func le32(_ v: UInt32) {
            d.append(UInt8(v & 0xFF)); d.append(UInt8((v >> 8) & 0xFF))
            d.append(UInt8((v >> 16) & 0xFF)); d.append(UInt8((v >> 24) & 0xFF))
        }
        d.append(Data("RIFF".utf8))
        le32(36 + dataSize)
        d.append(Data("WAVE".utf8))
        d.append(Data("fmt ".utf8))
        le32(16)
        le16(1) // PCM
        le16(1) // mono
        le32(UInt32(sampleRate))
        le32(UInt32(sampleRate * 2))
        le16(2)
        le16(16)
        d.append(Data("data".utf8))
        le32(dataSize)
        d.append(Data(count: Int(dataSize)))
        return d
    }

    private static func makeSolidPNG(width: Int, height: Int, r: UInt8, g: UInt8, b: UInt8) -> Data {
        let rep = NSBitmapImageRep(
            bitmapDataPlanes: nil, pixelsWide: width, pixelsHigh: height,
            bitsPerSample: 8, samplesPerPixel: 4, hasAlpha: true, isPlanar: false,
            colorSpaceName: .deviceRGB, bytesPerRow: width * 4, bitsPerPixel: 32
        )!
        if let ptr = rep.bitmapData {
            for i in 0..<(width * height) {
                ptr[i * 4] = r
                ptr[i * 4 + 1] = g
                ptr[i * 4 + 2] = b
                ptr[i * 4 + 3] = 255
            }
        }
        return rep.representation(using: .png, properties: [:]) ?? Data()
    }

    private static func buildStoredZip(_ files: [(String, Data)]) -> Data {
        func appendLE16(_ d: inout Data, _ v: UInt16) {
            d.append(UInt8(v & 0xFF)); d.append(UInt8((v >> 8) & 0xFF))
        }
        func appendLE32(_ d: inout Data, _ v: UInt32) {
            d.append(UInt8(v & 0xFF)); d.append(UInt8((v >> 8) & 0xFF))
            d.append(UInt8((v >> 16) & 0xFF)); d.append(UInt8((v >> 24) & 0xFF))
        }
        func crc32(_ data: Data) -> UInt32 {
            var crc: UInt32 = 0xFFFF_FFFF
            for b in data {
                crc ^= UInt32(b)
                for _ in 0..<8 {
                    crc = (crc & 1) != 0 ? (crc >> 1) ^ 0xEDB8_8320 : (crc >> 1)
                }
            }
            return ~crc
        }

        var body = Data()
        var central = Data()
        for (name, content) in files {
            let nameData = Data(name.utf8)
            let offset = UInt32(body.count)
            let crc = crc32(content)
            let size = UInt32(content.count)

            appendLE32(&body, 0x0403_4B50)
            appendLE16(&body, 20)
            appendLE16(&body, 0)
            appendLE16(&body, 0)
            appendLE16(&body, 0)
            appendLE16(&body, 0)
            appendLE32(&body, crc)
            appendLE32(&body, size)
            appendLE32(&body, size)
            appendLE16(&body, UInt16(nameData.count))
            appendLE16(&body, 0)
            body.append(nameData)
            body.append(content)

            appendLE32(&central, 0x0201_4B50)
            appendLE16(&central, 20)
            appendLE16(&central, 20)
            appendLE16(&central, 0)
            appendLE16(&central, 0)
            appendLE16(&central, 0)
            appendLE16(&central, 0)
            appendLE32(&central, crc)
            appendLE32(&central, size)
            appendLE32(&central, size)
            appendLE16(&central, UInt16(nameData.count))
            appendLE16(&central, 0)
            appendLE16(&central, 0)
            appendLE16(&central, 0)
            appendLE16(&central, 0)
            appendLE32(&central, 0)
            appendLE32(&central, offset)
            central.append(nameData)
        }
        let cdOffset = UInt32(body.count)
        let cdSize = UInt32(central.count)
        body.append(central)
        appendLE32(&body, 0x0605_4B50)
        appendLE16(&body, 0)
        appendLE16(&body, 0)
        appendLE16(&body, UInt16(files.count))
        appendLE16(&body, UInt16(files.count))
        appendLE32(&body, cdSize)
        appendLE32(&body, cdOffset)
        appendLE16(&body, 0)
        return body
    }

    @MainActor
    func testMacReaderWebViewDismantleBreaksRetainCycleAndAllowsDealloc() throws {
        let dir = FileManager.default.temporaryDirectory.appendingPathComponent("shuxi-wv-dealloc-\(UUID().uuidString)", isDirectory: true)
        try FileManager.default.createDirectory(at: dir, withIntermediateDirectories: true)
        defer { try? FileManager.default.removeItem(at: dir) }

        weak var weakController: MacFoliateReaderController?
        weak var weakWebView: ReaderMacWKWebView?
        autoreleasepool {
            let store = BookLocalStore(root: dir)
            let controller = MacFoliateReaderController(store: store)
            weakController = controller
            let view = MacReaderWebView(controller: controller, prefsProvider: { BookPrefs() })
            let coordinator = view.makeCoordinator()
            let config = WKWebViewConfiguration()
            config.setURLSchemeHandler(controller.schemeHandler, forURLScheme: BookSchemeHandler.scheme)
            config.userContentController.add(WeakEventBox(controller: controller), name: "readerBridge")
            let webView = ReaderMacWKWebView(frame: .zero, configuration: config)
            webView.navigationDelegate = coordinator
            controller.webView = webView
            weakWebView = webView
            MacReaderWebView.dismantleNSView(webView, coordinator: coordinator)
            XCTAssertNil(controller.webView)
            XCTAssertNil(webView.navigationDelegate)
        }
        XCTAssertNil(weakController, "MacFoliateReaderController must not leak after dismantleNSView")
        XCTAssertNil(weakWebView, "ReaderMacWKWebView must not leak after dismantleNSView")
    }

    @MainActor
    func testNegativeIDLocalBookPreservesProgressAndOutboxHighlightsDuringFlush() async throws {
        MacBooksStubURLProtocol.reset()
        let f = try await makeBatchCFixture(bookId: 501)
        defer { try? FileManager.default.removeItem(at: f.root) }
        let localId = -77
        let localBook = LibraryBook(id: localId, title: "本地未上传样书", fileExtension: "epub")
        f.life.books.library.insert(localBook, at: 0)
        f.life.books.activeReader = localBook
        f.life.enqueueOutbox(.importLocalBook(opId: "imp-77", localBookId: localId, localPath: f.root.appendingPathComponent("missing.epub").path, filename: "sample.epub"))
        f.life.enqueueOutbox(.addHighlight(opId: "hl-77", localId: -101, bookId: localId, cfi: "epubcfi(/6/4!/4/2/1:0)", quote: "保留划线", chapterTitle: "第一章", color: "amber"))

        _ = f.life.reportBookProgress(PendingBookProgress(
            bookId: localId, cfi: "epubcfi(/6/4!/4/2/1:12)", fraction: 0.42,
            chapterTitle: "第一章", chapterIndex: 0, pendingSeconds: 18,
            prefs: nil, updatedAt: Date(), client: "mac"
        ))
        XCTAssertEqual(f.life.books.local.pendingProgress()[localId]?.cfi, "epubcfi(/6/4!/4/2/1:12)")

        await f.life.flushBookOutbox()
        let remaining = f.life.books.outbox.all().map(\.id)
        XCTAssertTrue(remaining.contains("hl-77"), "Negative-ID highlight must not be silently destroyed during flush: \(remaining)")
        XCTAssertTrue(remaining.contains("imp-77"), "Active-reader local import must wait instead of being dropped")
    }

    @MainActor
    func testTTSSentenceResumePersistsPerBookAndChapter() {
        let bookId = 900_123
        BookTTSPlayer.saveSentenceIndex(14, bookId: bookId, chapterIndex: 3)
        XCTAssertEqual(BookTTSPlayer.loadSavedSentenceIndex(bookId: bookId, chapterIndex: 3), 14)
        XCTAssertNil(BookTTSPlayer.loadSavedSentenceIndex(bookId: bookId, chapterIndex: 4))
    }

    @MainActor
    func testBookLocalStoreTotalSizeIncludesSubdirectories() throws {
        let base = FileManager.default.temporaryDirectory.appendingPathComponent("shuxi-size-\(UUID().uuidString)", isDirectory: true)
        defer { try? FileManager.default.removeItem(at: base) }
        let booksDir = base.appendingPathComponent("Books", isDirectory: true)
        let enhDir = base.appendingPathComponent("Enhancements", isDirectory: true)
        let ttsDir = base.appendingPathComponent("BookTTSAudio", isDirectory: true)
        try FileManager.default.createDirectory(at: booksDir, withIntermediateDirectories: true)
        try FileManager.default.createDirectory(at: enhDir, withIntermediateDirectories: true)
        try FileManager.default.createDirectory(at: ttsDir, withIntermediateDirectories: true)
        try Data(repeating: 1, count: 100).write(to: booksDir.appendingPathComponent("1.epub"))
        try Data(repeating: 2, count: 250).write(to: enhDir.appendingPathComponent("ch0.json"))
        try Data(repeating: 3, count: 400).write(to: ttsDir.appendingPathComponent("s0.mp3"))
        try Data(repeating: 4, count: 999).write(to: booksDir.appendingPathComponent("2.epub.part"))

        let store = BookLocalStore(root: booksDir)
        XCTAssertEqual(store.totalSize(), 750)
    }

    // MARK: - 98 分加固回归测试

    @MainActor
    func testBookSchemeHandlerTrueRangeFileHandleReadAndStopCancellation() async throws {
        let root = FileManager.default.temporaryDirectory.appendingPathComponent("shuxi-range-\(UUID().uuidString)", isDirectory: true)
        try FileManager.default.createDirectory(at: root, withIntermediateDirectories: true)
        defer { try? FileManager.default.removeItem(at: root) }

        let bookRoot = root.appendingPathComponent("books", isDirectory: true)
        let store = BookLocalStore(
            root: bookRoot,
            coversDir: root.appendingPathComponent("covers", isDirectory: true),
            pendingURL: root.appendingPathComponent("pending.json")
        )
        // 写入 4096 字节带唯一索引模式的文件，模拟大 PDF/CBZ 随机字节切片读取
        var bytes = Data(count: 4096)
        for i in 0..<4096 { bytes[i] = UInt8((i * 13 + 7) & 0xFF) }
        let fileURL = store.localURL(for: 801, ext: "pdf")
        try bytes.write(to: fileURL)

        let directSlice = try BookSchemeHandler.readFileSlice(at: fileURL, range: 1200...1455)
        XCTAssertEqual(directSlice, bytes.subdata(in: 1200..<1456))

        let handler = BookSchemeHandler(bundleRoot: root, store: store)
        let webView = WKWebView(frame: .zero)

        // 1) 合法 Range 请求返回 206 与精确区间字节
        var rangeReq = URLRequest(url: BookSchemeHandler.bookURL(bookId: 801, ext: "pdf"))
        rangeReq.setValue("bytes=100-199", forHTTPHeaderField: "Range")
        let rangeTask = MockURLSchemeTask(request: rangeReq)
        handler.webView(webView, start: rangeTask)
        for _ in 0..<60 where !rangeTask.finished {
            try await Task.sleep(for: .milliseconds(15))
        }
        XCTAssertTrue(rangeTask.finished)
        let httpResp = try XCTUnwrap(rangeTask.response as? HTTPURLResponse)
        XCTAssertEqual(httpResp.statusCode, 206)
        XCTAssertEqual(httpResp.value(forHTTPHeaderField: "Content-Range"), "bytes 100-199/4096")
        XCTAssertEqual(rangeTask.receivedData, bytes.subdata(in: 100..<200))

        // 2) 越界 Range 返回 416
        var badRangeReq = URLRequest(url: BookSchemeHandler.bookURL(bookId: 801, ext: "pdf"))
        badRangeReq.setValue("bytes=99999-", forHTTPHeaderField: "Range")
        let badRangeTask = MockURLSchemeTask(request: badRangeReq)
        handler.webView(webView, start: badRangeTask)
        for _ in 0..<60 where !badRangeTask.finished {
            try await Task.sleep(for: .milliseconds(15))
        }
        XCTAssertEqual((badRangeTask.response as? HTTPURLResponse)?.statusCode, 416)

        // 3) webView(_:stop:) 取消保护：停止后不再投递任何响应或 finish
        var cancelReq = URLRequest(url: BookSchemeHandler.bookURL(bookId: 801, ext: "pdf"))
        cancelReq.setValue("bytes=0-1023", forHTTPHeaderField: "Range")
        let cancelledTask = MockURLSchemeTask(request: cancelReq)
        handler.webView(webView, start: cancelledTask)
        handler.webView(webView, stop: cancelledTask)
        try await Task.sleep(for: .milliseconds(120))
        XCTAssertNil(cancelledTask.response, "已 stop 的 WKURLSchemeTask 绝不能再收到 didReceive(response)")
        XCTAssertTrue(cancelledTask.receivedData.isEmpty)
        XCTAssertFalse(cancelledTask.finished, "已 stop 的 WKURLSchemeTask 绝不能再收到 didFinish()")
    }

    @MainActor
    func testOutbox4xxPoisonPillDoesNotBlockSubsequentOpsAndMidFlightOpenDoesNotDuplicateUpload() async throws {
        MacBooksStubURLProtocol.reset()
        let f = try await makeBatchCFixture(bookId: 610)
        defer { try? FileManager.default.removeItem(at: f.root) }

        // 1) 4xx 毒丸（422）必须出队且不阻塞后面的合法划线同步
        MacBooksStubURLProtocol.nextHighlightStatusCode = 422
        f.life.enqueueOutbox(.addHighlight(opId: "poison-422", localId: -201, bookId: 610, cfi: "epubcfi(/6/4!/4/2/1:0)", quote: "非法请求", chapterTitle: "第一章", color: "amber"))
        f.life.enqueueOutbox(.addHighlight(opId: "good-hl", localId: -202, bookId: 610, cfi: "epubcfi(/6/4!/4/2/1:5)", quote: "有效划线", chapterTitle: "第一章", color: "amber"))

        await f.life.flushBookOutbox()
        XCTAssertEqual(f.life.books.outbox.all().count, 0, "422 毒丸应被剔除，后续合法操作应完成同步")
        XCTAssertEqual(f.life.books.syncedHighlights[-202], 501001)
        XCTAssertNil(f.life.books.syncedHighlights[-201])

        // 2) 本地书上传中途被用户打开：上传完成后必须正常消项并重写依赖操作，再次 flush 不得重复上传
        let localId = -88
        let epubData = Self.makeMinimalEpub(title: "中途打开的本地书", lang: "zh", vertical: false)
        let srcFile = f.root.appendingPathComponent("midflight.epub")
        try epubData.write(to: srcFile)
        let installed = try f.life.books.local.install(tempFile: srcFile, bookId: localId, ext: "epub")
        let localBook = LibraryBook(id: localId, title: "中途打开的本地书", fileExtension: "epub")
        f.life.books.library.insert(localBook, at: 0)
        f.life.books.activeReader = nil

        f.life.enqueueOutbox(.importLocalBook(opId: "imp-88", localBookId: localId, localPath: installed.path, filename: "midflight.epub"))
        f.life.enqueueOutbox(.addHighlight(opId: "hl-88", localId: -203, bookId: localId, cfi: "epubcfi(/6/4!/4/2/1:2)", quote: "依赖本地书的划线", chapterTitle: "第一章", color: "amber"))

        MacBooksStubURLProtocol.uploadCallCount = 0
        MacBooksStubURLProtocol.uploadResponseBookId = 988
        MacBooksStubURLProtocol.onUploadRequest = { [life = f.life] in
            // 模拟上传 HTTP 发出后、响应尚未回来前，用户点开了这本本地书
            DispatchQueue.main.sync {
                life.books.activeReader = localBook
            }
        }

        await f.life.flushBookOutbox()
        XCTAssertEqual(MacBooksStubURLProtocol.uploadCallCount, 1)
        XCTAssertTrue(f.life.books.outbox.all().isEmpty, "上传成功落盘后队列必须消项并推完依赖划线")
        XCTAssertEqual(f.life.books.syncedHighlights[-203], 501001)
        XCTAssertTrue(f.life.books.library.contains(where: { $0.id == 988 }))

        // 再次刷新队列，绝不能重复上传同一本书
        await f.life.flushBookOutbox()
        XCTAssertEqual(MacBooksStubURLProtocol.uploadCallCount, 1, "已上传的本地书不得重复上传")
        MacBooksStubURLProtocol.reset()
    }

    @MainActor
    func testMacBookTTSDiskCacheHitLRUEvictionSleepPauseAndAccountScopedFontsAndDict() async throws {
        let root = FileManager.default.temporaryDirectory.appendingPathComponent("shuxi-tts-disk-\(UUID().uuidString)", isDirectory: true)
        try FileManager.default.createDirectory(at: root, withIntermediateDirectories: true)
        defer { try? FileManager.default.removeItem(at: root) }

        // 1) 磁盘缓存 LRU 淘汰（总上限 250 字节）
        let lruDir = root.appendingPathComponent("LRU", isDirectory: true)
        let lru = BookTTSDiskCache(directory: lruDir, maxBytes: 250)
        let dataA = Data(repeating: 0x11, count: 100)
        let dataB = Data(repeating: 0x22, count: 100)
        let dataC = Data(repeating: 0x33, count: 100)
        lru.store(dataA, forKey: "keyA")
        try await Task.sleep(for: .milliseconds(30))
        lru.store(dataB, forKey: "keyB")
        try await Task.sleep(for: .milliseconds(30))
        // 访问 keyA 刷新其 LRU 时间戳，使 keyB 成为最久未访问项
        XCTAssertEqual(lru.load(forKey: "keyA"), dataA)
        try await Task.sleep(for: .milliseconds(30))
        lru.store(dataC, forKey: "keyC")
        XCTAssertLessThanOrEqual(lru.totalSize(), 250)
        XCTAssertEqual(lru.load(forKey: "keyA"), dataA, "刚被命中的 keyA 应保留")
        XCTAssertNil(lru.load(forKey: "keyB"), "最久未用的 keyB 应被 LRU 淘汰")
        XCTAssertEqual(lru.load(forKey: "keyC"), dataC, "最新写入的 keyC 应保留")

        // 2) BookTTSPlayer 磁盘缓存命中：重听同一章无需二次调合成 + 休眠/路由变更自动暂停
        let f = try await makeBatchCFixture(bookId: 720)
        defer { try? FileManager.default.removeItem(at: f.root) }
        let player = BookTTSPlayer()
        let audioDir = root.appendingPathComponent("BookTTSAudio", isDirectory: true)
        player.configureDiskCache(directory: audioDir, maxBytes: 10 * 1024 * 1024, pinned: true)
        let wav = Self.makeSilentTestWAV(durationSeconds: 0.4)
        var synthCalls = 0
        player.customChapterLoader = { _, idx in
            guard idx == 0 else { return nil }
            return ("第一章", [ReaderTTSSentence(id: 0, pIdx: 0, start: 0, end: 6, text: "磁盘缓存命中。", visible: true)], 1)
        }
        player.customAudioProvider = { _, _, _, _, _ in
            synthCalls += 1
            return wav
        }
        let book = LibraryBook(id: 720, title: "听书磁盘缓存样书", fileExtension: "epub")
        let firstOK = await player.start(book: book, chapterIndex: 0, life: f.life)
        XCTAssertTrue(firstOK)
        for _ in 0..<40 where synthCalls == 0 {
            try await Task.sleep(for: .milliseconds(25))
        }
        XCTAssertEqual(synthCalls, 1)

        // 模拟系统休眠通知：自动暂停听书
        XCTAssertTrue(player.isPlaying)
        player.handleSystemSleepNotification()
        XCTAssertFalse(player.isPlaying)

        // 恢复后模拟音频路由切换：同样自动暂停
        player.resume()
        XCTAssertTrue(player.isPlaying)
        player.handleAudioRouteChanged()
        XCTAssertFalse(player.isPlaying)

        // 完全停止清掉内存缓存后，再次起播同一章：必须命中磁盘缓存，synthCalls 保持为 1
        player.stop()
        let replayOK = await player.start(book: book, chapterIndex: 0, life: f.life)
        XCTAssertTrue(replayOK)
        try await Task.sleep(for: .milliseconds(120))
        XCTAssertEqual(synthCalls, 1, "重听同一章应直接命中磁盘音频缓存，不再重复合成")
        player.stop()

        // 3) 账号隔离字体与离线词典目录
        let scopeA = ShuxiAccountStorage.scope(server: "https://hakoniwa.example.com", accountName: "FontUserA")
        let scopeB = ShuxiAccountStorage.scope(server: "https://hakoniwa.example.com", accountName: "FontUserB")
        let fontsA = ShuxiAccountStorage.makeCustomFontStore(scope: scopeA)
        let fontsB = ShuxiAccountStorage.makeCustomFontStore(scope: scopeB)
        let dictA = ShuxiAccountStorage.makeOfflineDictionary(scope: scopeA)
        let dictB = ShuxiAccountStorage.makeOfflineDictionary(scope: scopeB)
        defer {
            try? FileManager.default.removeItem(at: ShuxiAccountStorage.baseDirectory(scope: scopeA))
            try? FileManager.default.removeItem(at: ShuxiAccountStorage.baseDirectory(scope: scopeB))
        }
        XCTAssertNotEqual(fontsA.fontsDir.path, fontsB.fontsDir.path)
        XCTAssertNotEqual(dictA.dbURL.path, dictB.dbURL.path)

        let fakeFontURL = root.appendingPathComponent("ScopedTestFont.ttf")
        try Data(repeating: 0x41, count: 128).write(to: fakeFontURL)
        let imported = try fontsA.importFont(from: fakeFontURL)
        XCTAssertEqual(fontsA.list().map(\.fileName), [imported.fileName])
        XCTAssertTrue(fontsB.list().isEmpty, "账号 B 不应看到账号 A 导入的自定义字体")
        let scopedHandlerA = BookSchemeHandler(bundleRoot: root, store: ShuxiAccountStorage.makeLocalStore(scope: scopeA), fontStore: fontsA)
        let scopedHandlerB = BookSchemeHandler(bundleRoot: root, store: ShuxiAccountStorage.makeLocalStore(scope: scopeB), fontStore: fontsB)
        XCTAssertEqual(scopedHandlerA.resolve(path: "/font/\(imported.fileName)")?.lastPathComponent, imported.fileName)
        XCTAssertNil(scopedHandlerB.resolve(path: "/font/\(imported.fileName)"))
        XCTAssertTrue(fontsA.deleteFont(named: imported.fileName))
        XCTAssertTrue(fontsA.list().isEmpty)
    }

    @MainActor
    func testShuxiMacDelegateTerminationBroadcastFlushesActiveReaderAndOpenURLsImportsFile() async throws {
        let root = FileManager.default.temporaryDirectory.appendingPathComponent("shuxi-delegate-\(UUID().uuidString)", isDirectory: true)
        try FileManager.default.createDirectory(at: root, withIntermediateDirectories: true)
        defer { try? FileManager.default.removeItem(at: root) }

        let local = BookLocalStore(
            root: root.appendingPathComponent("books", isDirectory: true),
            coversDir: root.appendingPathComponent("covers", isDirectory: true),
            pendingURL: root.appendingPathComponent("pending.json")
        )
        let outbox = BookOutboxStore(url: root.appendingPathComponent("outbox.json"))
        let cache = LocalSnapshotCache(directory: root.appendingPathComponent("snapshots", isDirectory: true))
        let life = ShuxiModel(books: BooksStore(local: local, outbox: outbox), snapshotCache: cache)

        let vm = MacEPUBReaderViewModel(book: LibraryBook(id: 880, title: "退出强刷测试书", fileExtension: "epub"), localStore: local)
        vm.opened = true
        vm.remoteSettled = true
        vm.currentCFI = "epubcfi(/6/14!/4/2/1:28)"
        vm.currentFraction = 0.66
        vm.currentChapterTitle = "第七章"
        vm.currentChapterIndex = 6

        var flushNotified = false
        let token = NotificationCenter.default.addObserver(
            forName: .shuxiWillTerminateFlushReaders,
            object: nil,
            queue: nil
        ) { _ in
            MainActor.assumeIsolated {
                flushNotified = true
                vm.reportCurrent(life: life, force: true)
            }
        }
        defer { NotificationCenter.default.removeObserver(token) }

        let delegate = ShuxiMacDelegate()
        // 1) 未 bind 前收到的深链先缓存，bind 后自动消费
        let epubURL = root.appendingPathComponent("FinderOpened.epub")
        try Self.makeMinimalEpub(title: "Finder 打开的书", lang: "zh", vertical: false).write(to: epubURL)
        delegate.handleOpenURLs([epubURL])
        delegate.bind(life)
        for _ in 0..<40 where life.books.activeReader == nil {
            try await Task.sleep(for: .milliseconds(25))
        }
        XCTAssertEqual(life.books.activeReader?.displayTitle, "FinderOpened")

        // 2) applicationShouldTerminate 同步广播退出强刷通知并把阅读器最新位置写入待同步队列
        var terminationCompleted = false
        delegate.terminationReplyHandler = { _, shouldTerminate in
            if shouldTerminate { terminationCompleted = true }
        }
        let reply = delegate.applicationShouldTerminate(NSApplication.shared)
        XCTAssertEqual(reply, .terminateLater)
        XCTAssertTrue(flushNotified, "applicationShouldTerminate 必须同步广播 shuxiWillTerminateFlushReaders")
        XCTAssertEqual(local.pendingProgress()[880]?.cfi, "epubcfi(/6/14!/4/2/1:28)")
        XCTAssertEqual(local.pendingProgress()[880]?.chapterTitle, "第七章")
        for _ in 0..<40 where !terminationCompleted {
            try await Task.sleep(for: .milliseconds(25))
        }
        XCTAssertTrue(terminationCompleted, "离线补传完成后必须放行退出")
    }

    func testComicBubbleOCRViewRectConvertsVisionCoordinates() {
        // Vision 原点在左下角 (0.1, 0.2), 宽 0.3 高 0.1 -> SwiftUI 原点在左上角 y = (1 - 0.3) * 1000 = 700
        let box = CGRect(x: 0.1, y: 0.2, width: 0.3, height: 0.1)
        let rect = MacComicBubbleOCR.viewRect(from: box, in: CGSize(width: 500, height: 1000))
        XCTAssertEqual(rect.minX, 47, accuracy: 0.5)
        XCTAssertEqual(rect.minY, 698, accuracy: 0.5)
        XCTAssertEqual(rect.width, 156, accuracy: 0.5)
        XCTAssertEqual(rect.height, 104, accuracy: 0.5)
    }

    func testPDFNightThemeCanvasColorIsLightComplementOfWarmBlack() throws {
        let nightCanvas = try XCTUnwrap(MacPDFPaperTheme.night.canvasBackgroundColor.usingColorSpace(.sRGB))
        XCTAssertGreaterThan(nightCanvas.redComponent, 0.85, "夜读画布反色前必须用浅底，避免反色后变成刺眼白底")
        XCTAssertGreaterThan(nightCanvas.greenComponent, 0.85)
        XCTAssertGreaterThan(nightCanvas.blueComponent, 0.85)
        let nightOuter = try XCTUnwrap(MacPDFPaperTheme.night.backgroundColor.usingColorSpace(.sRGB))
        XCTAssertLessThan(nightOuter.redComponent, 0.2)
    }

    @MainActor
    func testDeleteLocalOnlyImportRemovesBookSnapshotAndOutbox() async throws {
        let root = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString, isDirectory: true)
        try FileManager.default.createDirectory(at: root, withIntermediateDirectories: true)
        defer { try? FileManager.default.removeItem(at: root) }

        let local = BookLocalStore(
            root: root.appendingPathComponent("books", isDirectory: true),
            coversDir: root.appendingPathComponent("covers", isDirectory: true),
            pendingURL: root.appendingPathComponent("pending.json")
        )
        let outbox = BookOutboxStore(url: root.appendingPathComponent("outbox.json"))
        let cache = LocalSnapshotCache(directory: root.appendingPathComponent("snapshots", isDirectory: true))
        let life = ShuxiModel(books: BooksStore(local: local, outbox: outbox), snapshotCache: cache)

        let epubSrc = root.appendingPathComponent("LocalOnly.epub")
        try Self.makeMinimalEpub(title: "仅本机书", lang: "zh", vertical: false).write(to: epubSrc)
        let imported = try await life.importBookToLocal(epubSrc)
        XCTAssertTrue(imported.isLocalOnlyImport)
        XCTAssertTrue(life.books.library.contains { $0.id == imported.id })
        life.enqueueOutbox(.addHighlight(opId: "op1", localId: -1, bookId: imported.id, cfi: "epubcfi(/6/2!/4/2)", quote: "测", chapterTitle: "一", color: "amber"))
        XCTAssertEqual(life.books.outboxCount, 1)

        life.deleteLocalBook(imported)

        XCTAssertFalse(life.books.library.contains { $0.id == imported.id }, "删除仅本机导入的书后不能留下僵尸卡片")
        XCTAssertFalse(life.books.isLocal(imported))
        XCTAssertEqual(life.books.outboxCount, 0, "关联该本机书的待同步记录应一并清除")
        XCTAssertEqual(life.noticeMessage, "已删除本机导入的书籍")
    }

    @MainActor
    func testLocalTXTImportGeneratesReadableVirtualEPUBWithoutNetwork() async throws {
        let root = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString, isDirectory: true)
        try FileManager.default.createDirectory(at: root, withIntermediateDirectories: true)
        defer { try? FileManager.default.removeItem(at: root) }

        let local = BookLocalStore(
            root: root.appendingPathComponent("books", isDirectory: true),
            coversDir: root.appendingPathComponent("covers", isDirectory: true),
            pendingURL: root.appendingPathComponent("pending.json")
        )
        let outbox = BookOutboxStore(url: root.appendingPathComponent("outbox.json"))
        let cache = LocalSnapshotCache(directory: root.appendingPathComponent("snapshots", isDirectory: true))
        let life = ShuxiModel(books: BooksStore(local: local, outbox: outbox), snapshotCache: cache)

        let txtSrc = root.appendingPathComponent("夏日笔记.txt")
        let content = "第一章 清晨\n太阳刚刚升起，庭院里满是蝉鸣。\n\n第二章 午后\n微风吹过书页，风铃轻响。\n"
        try Data(content.utf8).write(to: txtSrc)

        let imported = try await life.importBookToLocal(txtSrc)
        XCTAssertEqual(imported.localExt, "txt")
        XCTAssertTrue(life.books.isLocal(imported))

        // 即使没有 client（纯离线）也能直接命中本机虚拟 EPUB，绝不会请求负 ID 报 404
        let readableURL = try await life.ensureBookLocal(imported)
        XCTAssertEqual(readableURL.pathExtension, "epub")
        let archive = try XCTUnwrap(BookEpubStreamArchive.open(fileURL: readableURL))
        let toc = archive.extractTOCEntries()
        XCTAssertGreaterThanOrEqual(toc.count, 2)
        XCTAssertEqual(toc.first?.title, "第一章 清晨")
    }

    @MainActor
    func testHTTP401SetsAuthExpiredEvenWhenLocalShelfSnapshotExists() async throws {
        let root = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString, isDirectory: true)
        try FileManager.default.createDirectory(at: root, withIntermediateDirectories: true)
        defer { try? FileManager.default.removeItem(at: root) }

        let local = BookLocalStore(
            root: root.appendingPathComponent("books", isDirectory: true),
            coversDir: root.appendingPathComponent("covers", isDirectory: true),
            pendingURL: root.appendingPathComponent("pending.json")
        )
        let outbox = BookOutboxStore(url: root.appendingPathComponent("outbox.json"))
        let cache = LocalSnapshotCache(directory: root.appendingPathComponent("snapshots", isDirectory: true))
        let life = ShuxiModel(books: BooksStore(local: local, outbox: outbox), snapshotCache: cache)
        life.books.library = [LibraryBook(id: 99, title: "离线缓存书", fileExtension: "epub")]

        MacBooksStubURLProtocol.reset()
        MacBooksStubURLProtocol.forceUnauthorized = true
        defer {
            MacBooksStubURLProtocol.reset()
            BookNetworkMonitor.shared.onReconnect = nil
        }

        let cfg = URLSessionConfiguration.ephemeral
        cfg.protocolClasses = [MacBooksStubURLProtocol.self]
        life.client = try LifeClient(server: "https://hakoniwa.example.com", key: "", sessionToken: "expired", session: URLSession(configuration: cfg))

        await life.loadBooks(force: true)

        XCTAssertTrue(life.authExpired, "收到 401 后即使有本地书架快照也不能静默吞掉，必须标记 authExpired")
        XCTAssertEqual(life.books.library.count, 1, "登录过期后仍应保留离线可读的书架快照")
    }

    @MainActor
    func testMacEPUBSavesUserNavigationBeforeRemoteSettlesAndCapsIdleReadingTime() async throws {
        let root = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString, isDirectory: true)
        try FileManager.default.createDirectory(at: root, withIntermediateDirectories: true)
        defer { try? FileManager.default.removeItem(at: root) }

        let local = BookLocalStore(
            root: root.appendingPathComponent("books", isDirectory: true),
            coversDir: root.appendingPathComponent("covers", isDirectory: true),
            pendingURL: root.appendingPathComponent("pending.json")
        )
        let outbox = BookOutboxStore(url: root.appendingPathComponent("outbox.json"))
        let cache = LocalSnapshotCache(directory: root.appendingPathComponent("snapshots", isDirectory: true))
        let life = ShuxiModel(books: BooksStore(local: local, outbox: outbox), snapshotCache: cache)

        let vm = MacEPUBReaderViewModel(book: LibraryBook(id: 303, title: "弱网进度测试", fileExtension: "epub"), localStore: local)
        let t0 = Date(timeIntervalSince1970: 1_766_000_000)
        vm.opened = true
        vm.remoteSettled = false
        vm.resumeReadingClock(at: t0)
        vm.hasUserNavigated = true
        vm.currentCFI = "epubcfi(/6/10!/4/2/1:18)"
        vm.currentFraction = 0.55
        vm.currentChapterTitle = "第五章"
        vm.currentChapterIndex = 4

        // 即使 remoteSettled == false，用户真实翻页后也必须写入待传队列
        vm.reportCurrent(life: life, force: true, now: t0.addingTimeInterval(40))
        XCTAssertEqual(local.pendingProgress()[303]?.cfi, "epubcfi(/6/10!/4/2/1:18)")
        XCTAssertEqual(local.pendingProgress()[303]?.pendingSeconds ?? 0, 40, accuracy: 0.5)

        // 挂机 30 分钟无交互：只应记到 5 分钟截断上限（300 秒），不能灌水 1800 秒
        let idleElapsed = vm.accountableSeconds(now: t0.addingTimeInterval(40 + 1800))
        XCTAssertLessThanOrEqual(idleElapsed, MacEPUBReaderViewModel.idleCutoff)
        vm.pauseReadingClock(life: life, at: t0.addingTimeInterval(40 + 1800))
        XCTAssertTrue(vm.isSessionPaused)
        XCTAssertEqual(vm.accountableSeconds(now: t0.addingTimeInterval(40 + 3600)), 0, accuracy: 0.01)
    }

    @MainActor
    func testMacTTSFractionUsesIntraChapterProgressAndFlushesOnTermination() async throws {
        // 刚进末章（第 10 章，index 9，第 0 句）应为 90% 而非 99%
        XCTAssertEqual(
            BookTTSPlayer.listeningFraction(chapterIndex: 9, totalChapters: 10, sentenceIndex: 0, sentenceCount: 40),
            0.90,
            accuracy: 0.001
        )
        XCTAssertEqual(
            BookTTSPlayer.listeningFraction(chapterIndex: 9, totalChapters: 10, sentenceIndex: 20, sentenceCount: 40),
            0.95,
            accuracy: 0.001
        )

        let root = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString, isDirectory: true)
        try FileManager.default.createDirectory(at: root, withIntermediateDirectories: true)
        defer { try? FileManager.default.removeItem(at: root) }
        let local = BookLocalStore(
            root: root.appendingPathComponent("books", isDirectory: true),
            coversDir: root.appendingPathComponent("covers", isDirectory: true),
            pendingURL: root.appendingPathComponent("pending.json")
        )
        let life = ShuxiModel(
            books: BooksStore(local: local, outbox: BookOutboxStore(url: root.appendingPathComponent("outbox.json"))),
            snapshotCache: LocalSnapshotCache(directory: root.appendingPathComponent("snapshots", isDirectory: true))
        )
        let player = life.books.ttsPlayer
        let book = LibraryBook(id: 717, title: "退出保断点", fileExtension: "epub")
        player.customChapterLoader = { _, idx in
            (
                title: "第 \(idx + 1) 章",
                sentences: (0..<10).map { i in
                    ReaderTTSSentence(id: i, pIdx: i, start: 0, end: 4, text: "第\(i)句。", spokenText: "第\(i)句。", visible: true)
                },
                totalChapters: 10
            )
        }
        player.customAudioProvider = { _, _, _, _, _ in Data() }
        let ok = await player.start(book: book, chapterIndex: 4, startSentence: 6, life: life)
        XCTAssertTrue(ok)
        NotificationCenter.default.post(name: .shuxiWillTerminateFlushReaders, object: nil)
        XCTAssertEqual(BookTTSPlayer.loadSavedSentenceIndex(bookId: 717, chapterIndex: 4), 6)
        XCTAssertEqual(local.pendingProgress()[717]?.fraction ?? 0, 0.46, accuracy: 0.005)
        player.stop()
    }

    func testBookLocalStoreTotalSizeCountsCoversAndTTSAudioWithoutDoubleCounting() throws {
        let root = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString, isDirectory: true)
        let docsBooks = root.appendingPathComponent("Documents/HakoniwaBooks", isDirectory: true)
        let cachesCovers = root.appendingPathComponent("Caches/BookCovers", isDirectory: true)
        let cachesTTS = root.appendingPathComponent("Caches/BookTTSAudio", isDirectory: true)
        try FileManager.default.createDirectory(at: docsBooks.appendingPathComponent("Enhancements", isDirectory: true), withIntermediateDirectories: true)
        try FileManager.default.createDirectory(at: cachesCovers, withIntermediateDirectories: true)
        try FileManager.default.createDirectory(at: cachesTTS, withIntermediateDirectories: true)
        defer { try? FileManager.default.removeItem(at: root) }

        try Data(repeating: 1, count: 1000).write(to: docsBooks.appendingPathComponent("1.epub"))
        try Data(repeating: 2, count: 200).write(to: docsBooks.appendingPathComponent("Enhancements/1.json"))
        try Data(repeating: 3, count: 300).write(to: cachesCovers.appendingPathComponent("1.img"))
        try Data(repeating: 4, count: 500).write(to: cachesTTS.appendingPathComponent("a.audio"))

        let store = BookLocalStore(
            root: docsBooks,
            coversDir: cachesCovers,
            pendingURL: root.appendingPathComponent("pending.json")
        )
        XCTAssertEqual(store.totalSize(), 2000, "应准确计入书文件、Enhancements、BookCovers 与 BookTTSAudio 且绝不重复累加")
    }
}

private final class MockURLSchemeTask: NSObject, WKURLSchemeTask {
    let request: URLRequest
    var response: URLResponse?
    var receivedData = Data()
    var finished = false
    var failedError: Error?

    init(request: URLRequest) {
        self.request = request
    }

    func didReceive(_ response: URLResponse) {
        self.response = response
    }

    func didReceive(_ data: Data) {
        self.receivedData.append(data)
    }

    func didFinish() {
        self.finished = true
    }

    func didFailWithError(_ error: Error) {
        self.failedError = error
    }
}

private final class WeakEventBox: NSObject, WKScriptMessageHandler {
    weak var controller: MacFoliateReaderController?
    init(controller: MacFoliateReaderController) { self.controller = controller }
    func userContentController(_ userContentController: WKUserContentController, didReceive message: WKScriptMessage) {
        guard message.name == "readerBridge" else { return }
        MainActor.assumeIsolated {
            controller?.receive(message.body)
        }
    }
}

/// 批次 C 离线同步用的假服务端：记录每一次请求的顺序与请求体，并按需回放冲突或失败。
private final class MacBooksStubURLProtocol: URLProtocol {
    nonisolated(unsafe) static var methods: [String] = []
    nonisolated(unsafe) static var bodies: [[String: Any]] = []
    nonisolated(unsafe) static var conflictNext = false
    nonisolated(unsafe) static var conflictRemoteCFI = "epubcfi(/6/12!/4/2/1:3)"
    nonisolated(unsafe) static var failNextHighlight = false
    nonisolated(unsafe) static var nextHighlightStatusCode: Int? = nil
    nonisolated(unsafe) static var goneNext = false
    nonisolated(unsafe) static var mangaPagePNG = Data()
    nonisolated(unsafe) static var uploadResponseBookId: Int? = nil
    nonisolated(unsafe) static var uploadCallCount = 0
    nonisolated(unsafe) static var onUploadRequest: (() -> Void)? = nil
    nonisolated(unsafe) static var forceUnauthorized = false

    static func reset() {
        methods = []
        bodies = []
        conflictNext = false
        failNextHighlight = false
        nextHighlightStatusCode = nil
        goneNext = false
        uploadResponseBookId = nil
        uploadCallCount = 0
        onUploadRequest = nil
        forceUnauthorized = false
    }

    private static func recordBody(_ request: URLRequest) -> [String: Any] {
        // URLProtocol 拿到的 POST/PUT 请求体常在 httpBodyStream 里，httpBody 是空的。
        var data = request.httpBody
        if data == nil, let stream = request.httpBodyStream {
            stream.open()
            defer { stream.close() }
            var chunks = [Data]()
            var buf = [UInt8](repeating: 0, count: 4096)
            while stream.hasBytesAvailable {
                let read = stream.read(&buf, maxLength: buf.count)
                if read <= 0 { break }
                chunks.append(Data(bytes: buf[0..<read]))
            }
            data = chunks.isEmpty ? nil : Data(chunks.joined())
        }
        guard let data,
              let obj = (try? JSONSerialization.jsonObject(with: data)) as? [String: Any] else { return [:] }
        return obj
    }

    override class func canInit(with request: URLRequest) -> Bool { true }
    override class func canonicalRequest(for request: URLRequest) -> URLRequest { request }

    override func startLoading() {
        let url = request.url!
        let method = request.httpMethod ?? "GET"
        Self.methods.append(method)
        let body = Self.recordBody(request)
        Self.bodies.append(body)

        if Self.forceUnauthorized {
            reply(url: url, status: 401, json: #"{"detail":"unauthorized"}"#)
            return
        }

        if method == "PUT" && url.path.hasSuffix("/reading") {
            let json: String
            if Self.conflictNext {
                Self.conflictNext = false
                json = """
                {"ok":true,"positionConflict":true,"countedSeconds":0,"remoteState":{"cfi":"\(Self.conflictRemoteCFI)","fraction":0.8,"chapterTitle":"第四章","currentChapterIndex":3}}
                """
            } else {
                json = #"{"ok":true,"countedSeconds":30}"#
            }
            reply(url: url, status: 200, json: json)
            return
        }

        if method == "POST" && url.path.hasSuffix("/highlights") {
            if let code = Self.nextHighlightStatusCode {
                Self.nextHighlightStatusCode = nil
                reply(url: url, status: code, json: #"{"detail":"非法参数"}"#)
                return
            }
            if Self.failNextHighlight {
                Self.failNextHighlight = false
                reply(url: url, status: 503, json: #"{"detail":"服务暂不可用"}"#)
                return
            }
            let quote = (body["quote"] as? String) ?? ""
            reply(url: url, status: 200, json: #"{"highlight":{"id":501001,"cfi":"epubcfi(/6/8!/4/2/1:9)","quote":"\#(quote)","note":"","chapterTitle":"第二章","color":"amber"}}"#)
            return
        }

        if method == "DELETE" && Self.goneNext {
            Self.goneNext = false
            reply(url: url, status: 404, json: #"{"detail":"书签不存在"}"#)
            return
        }

        if method == "GET" && url.path.hasSuffix("/chapters") {
            reply(url: url, status: 200, json: #"{"items":[{"id":1,"title":"第1话","locked":false},{"id":2,"title":"第2话","locked":false}]}"#)
            return
        }

        if method == "GET" && url.path.contains("/api/books/manga/") {
            let comps = url.path.split(separator: "/").map(String.init)
            // api / books / manga / {book} / {chapter}
            if comps.count == 5 {
                reply(url: url, status: 200, json: #"{"count":2}"#)
                return
            }
            // api / books / manga / {book} / {chapter} / {page}
            if comps.count == 6 {
                let resp = HTTPURLResponse(url: url, statusCode: 200, httpVersion: "HTTP/1.1", headerFields: ["Content-Type": "image/png"])!
                client?.urlProtocol(self, didReceive: resp, cacheStoragePolicy: .notAllowed)
                client?.urlProtocol(self, didLoad: Self.mangaPagePNG)
                client?.urlProtocolDidFinishLoading(self)
                return
            }
        }

        if method == "POST" && url.path.contains("/api/books/upload") {
            Self.uploadCallCount += 1
            if let hook = Self.onUploadRequest {
                Self.onUploadRequest = nil
                hook()
            }
            if let uploadedId = Self.uploadResponseBookId {
                reply(
                    url: url,
                    status: 200,
                    json: #"{"reused":false,"book":{"id":\#(uploadedId),"title":"已上传样书","authors":"","extension":"epub","readable":true,"file_exists":true}}"#
                )
                return
            }
            let err = URLError(.notConnectedToInternet)
            client?.urlProtocol(self, didFailWithError: err)
            return
        }

        if method == "GET" && url.path.hasSuffix("/api/chat/threads") {
            reply(url: url, status: 200, json: #"{"pinned":[{"id":42,"title":"主对话","pin":"main","archived":false}],"threads":[]}"#)
            return
        }

        if method == "GET" && url.path.hasSuffix("/api/chat/threads/42") {
            reply(url: url, status: 200, json: #"{"thread":{"id":42,"title":"主对话","pin":"main","archived":false},"messages":[]}"#)
            return
        }

        if method == "POST" && url.path.hasSuffix("/api/chat/threads/42/messages") {
            let sse = """
            event: start
            data: {"thread":{"id":42,"title":"主对话","pin":"main","archived":false},"user":{"id":101,"role":"user","parts":[{"type":"text","text":"这段怎么理解？"}]},"assistant":{"id":102,"role":"assistant","parts":[],"status":"streaming"}}

            event: nijika
            data: {"message_id":102,"said":"","status":"streaming","text":"在已读范围内"}

            event: done
            data: {"message":{"id":102,"role":"assistant","parts":[{"type":"text","text":"在已读范围内，这一句呼应了开头的静谧气氛。"}],"status":"done"}}

            """
            let resp = HTTPURLResponse(url: url, statusCode: 200, httpVersion: "HTTP/1.1", headerFields: ["Content-Type": "text/event-stream"])!
            client?.urlProtocol(self, didReceive: resp, cacheStoragePolicy: .notAllowed)
            client?.urlProtocol(self, didLoad: Data(sse.utf8))
            client?.urlProtocolDidFinishLoading(self)
            return
        }

        reply(url: url, status: 200, json: #"{"ok":true}"#)
    }

    private func reply(url: URL, status: Int, json: String) {
        let resp = HTTPURLResponse(url: url, statusCode: status, httpVersion: "HTTP/1.1", headerFields: ["Content-Type": "application/json"])!
        client?.urlProtocol(self, didReceive: resp, cacheStoragePolicy: .notAllowed)
        client?.urlProtocol(self, didLoad: Data(json.utf8))
        client?.urlProtocolDidFinishLoading(self)
    }

    override func stopLoading() {}
}
