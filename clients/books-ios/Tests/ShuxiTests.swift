import Compression
import PDFKit
import SQLite3
import XCTest
import JavaScriptCore
import WebKit
@testable import Shuxi

/// 书箱：本机永久书库、文件头校验、离线进度队列、免 WebKit 秒起播、多角色台本与深链。
final class BooksTests: XCTestCase {
    @MainActor
    func testListeningContentsSelectsNearestPrecedingHeading() {
        XCTAssertEqual(ShuxiHeadlessTOCSheet.highlightedIndex([2, 11, 7], chapter: 13), 11)
        XCTAssertEqual(ShuxiHeadlessTOCSheet.highlightedIndex([2, 11, 7], chapter: 7), 7)
        XCTAssertEqual(ShuxiHeadlessTOCSheet.highlightedIndex([], chapter: 0), 0)
    }

    func testPlaybackRateLabelsPreserveDistinctSpeeds() {
        XCTAssertEqual(BookTTSPlayer.rates.map(BookTTSPlayer.rateLabel),
                       ["0.75×", "0.8×", "0.9×", "1×", "1.1×", "1.15×", "1.25×", "1.5×", "1.75×", "2×"])
    }

    @MainActor
    func testSearchPreservesTitleAndCancelsObsoleteRequests() throws {
        let title = "C++ & Swift #1 = 入門"
        let path = ShuxiModel.searchPath(query: title, ext: "epub")
        let parts = try XCTUnwrap(URLComponents(string: path))
        XCTAssertFalse(path.contains("+"))
        XCTAssertEqual(parts.queryItems?.map(\.value), [title, "epub", "20"])
        let store = BooksStore()
        store.searchTask = Task { }
        let previous = store.searchTask
        store.searching = true
        store.searchTerm = title
        store.searchError = "上次请求"
        store.clearSearch()
        XCTAssertTrue(previous?.isCancelled == true)
        XCTAssertNil(store.searchTask)
        XCTAssertFalse(store.searching)
        XCTAssertTrue(store.searchTerm.isEmpty)
        XCTAssertNil(store.searchError)
    }

    @MainActor
    func testListeningAndReadingSharePresentationWithoutRestartingAudio() {
        let model = ShuxiModel()
        let book = LibraryBook(id: 42, title: "原文", fileExtension: "epub", readable: true)
        let player = model.books.ttsPlayer
        player.installDebugPreviewState(book: book, chapterIndex: 3, chapterTitle: "四",
            sentences: [ReaderTTSSentence(id: 0, pIdx: 0, start: 0, end: 2, text: "你好", isDialogue: false, visible: true)],
            currentIndex: 0, speakers: [:], emotions: [:])
        model.presentDramaStage()
        XCTAssertTrue(model.isNowPlayingPresented)
        XCTAssertNil(model.books.activeReader)
        model.openReaderFromNowPlaying(book)
        XCTAssertNotNil(model.books.presentation)
        XCTAssertEqual(model.books.activeReader?.id, book.id)
        model.presentDramaStage()
        XCTAssertFalse(model.isNowPlayingPresented)
        XCTAssertEqual(model.books.readerDisplayMode, .dramaTranscript)
        XCTAssertEqual(model.books.activeReader?.id, book.id)
        model.books.activeReader = nil
        XCTAssertNil(model.books.presentation)
        XCTAssertTrue(player.isPlayingBook(book.id))
        XCTAssertEqual(player.activeChapterIndex, 3)
        XCTAssertFalse(player.isPlaying)
    }


    @MainActor
    func testHeadlessListeningStartsWithoutWebViewAndRoutesShuxiDeepLinks() async throws {
        let dir = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
        defer { try? FileManager.default.removeItem(at: dir) }
        let (local, base) = tempStore()
        defer { try? FileManager.default.removeItem(at: base) }
        let outbox = BookOutboxStore(url: dir.appendingPathComponent("outbox.json"))
        let life = ShuxiModel(books: BooksStore(local: local, outbox: outbox), snapshotCache: LocalSnapshotCache(directory: dir))
        XCTAssertNil(life.client)
        var book = LibraryBook(id: 880_006, title: "听书测试", authors: "入間人間", fileExtension: "epub", readable: true)
        book.language = "ja"
        life.books.library = [book]

        life.handleDeepLink(URL(string: "shuxi://books/880006")!)
        XCTAssertEqual(life.books.activeReader?.id, book.id)
        life.books.activeReader = nil

        life.handleDeepLink(URL(string: "shuxi://books")!)
        XCTAssertEqual(life.selectedTab, .shelf)

        let chap = BookTTSChapterEnvelope(
            chapterIndex: 2,
            chapterTitle: "体育館の二階",
            totalChapters: 7,
            hasNext: true,
            sentences: [
                BookTTSServerSentence(id: 0, pIdx: 0, start: 0, end: 12, text: "放課後、二階へ上がった。", spokenText: "放課後、二階へ上がった。", isDialogue: false, visible: false),
                BookTTSServerSentence(id: 1, pIdx: 1, start: 0, end: 14, text: "「ねえ、安達。」", spokenText: "「ねえ、安達。」", isDialogue: true, visible: false),
            ]
        )
        let started = await life.startHeadlessListening(book: book, preloadedChapter: chap)
        XCTAssertTrue(started)
        XCTAssertTrue(life.books.ttsPlayer.isActive)
        XCTAssertTrue(life.isNowPlayingPresented)
        XCTAssertEqual(life.books.ttsPlayer.activeChapterIndex, 2)
        XCTAssertEqual(life.books.ttsPlayer.sentencesSnapshot.count, 2)
        life.books.ttsPlayer.stop()
        XCTAssertNil(local.pendingProgress()[book.id], "无有效收听时长时，停止播放不能覆盖阅读位置")
    }

    func testSeriesPreservesShelfOrderAndVolumeIdentity() throws {
        let books = try [10, 99, 2, 1].map { number -> LibraryBook in
            var book = LibraryBook(id: number, title: "样书")
            if number != 99 { book.series = .init(key: "sample", title: "样书", volume: number) }
            return try JSONDecoder().decode(LibraryBook.self, from: JSONEncoder().encode(book))
        }
        let shelf = BookShelfGroups(books)
        XCTAssertEqual(shelf.rows.map(\.id), [10, 99])
        XCTAssertEqual(shelf.volumes["sample"]?.map(\.id), [1, 2, 10])
        XCTAssertTrue(BookShelfGroups([books[0]]).volumes.isEmpty)
        XCTAssertTrue(BookShelfGroups([books[0], books[0]]).volumes.isEmpty)
    }

    func testMangaShelfDoesNotCollideWithFileOrLosePosition() throws {
        let data = Data(#"{"items":[{"id":193,"lang":"copy","title":"漫画","progress":{"chapter":{"title":"第四话"},"page":9,"count":20,"at":1760000000000}},{"id":194,"lang":"copy","title":"已移除","pinned":false}]}"#.utf8)
        let shelf = try JSONDecoder().decode(MangaShelf.self, from: data)
        let rows = [LibraryBook(id: 193, title: "图书")] + shelf.items.compactMap(\.shelfRow)
        XCTAssertEqual(rows.map(\.id), [193, -193])
        XCTAssertEqual(rows.last?.reading.chapterTitle, "第四话 · 10 / 20 页")
        XCTAssertEqual(rows.last?.reading.fraction, 0.5)
        XCTAssertEqual(shelf.items[0].route(resume: true).first(where: { $0.name == "id" })?.value, "193")
    }

    @MainActor
    func testNativeMangaStoreCatalogOfflineRetryAndOwnerShelfSync() async throws {
        let dir = FileManager.default.temporaryDirectory.appendingPathComponent("NativeMangaTest-\(UUID().uuidString)")
        defer { try? FileManager.default.removeItem(at: dir) }

        let config = URLSessionConfiguration.ephemeral
        config.protocolClasses = [NativeMangaMockURLProtocol.self]
        NativeMangaMockURLProtocol.reset()
        let client = try LifeClient(
            server: "https://example.invalid",
            key: "fixture",
            sessionToken: nil,
            session: URLSession(configuration: config)
        )

        let store = MangaNativeStore(root: dir)
        let cat = try await store.fetchCatalog(client: client, lang: .copy, page: 1, query: "")
        XCTAssertEqual(cat.items.map(\.id), [58])

        let book = MangaTitle(id: 58, title: "样书", lang: "copy")
        let ch = MangaChapter(id: 1, title: "第一话", locked: false)
        store.startDownload(book: book, chapter: ch, client: client)

        for _ in 0..<100 {
            if store.isChapterDownloaded(bookId: 58, chapterId: 1) { break }
            try await Task.sleep(for: .milliseconds(50))
        }
        XCTAssertTrue(store.isChapterDownloaded(bookId: 58, chapterId: 1))
        XCTAssertEqual(NativeMangaMockURLProtocol.page0Requests, 2)

        // 验证无网络/client=nil 时也能直接从本机离线目录读取页数据
        let offlineBytes = try await store.loadPageData(client: nil, bookId: 58, chapterId: 1, pageIndex: 0)
        XCTAssertEqual(offlineBytes, NativeMangaMockURLProtocol.samplePNG)

        store.togglePin(book: book, client: client)
        store.saveProgress(book: book, chapter: ch, page: 1, count: 2, client: client)
        await store.flushOutbox(client: client)

        XCTAssertTrue(NativeMangaMockURLProtocol.paths.contains("/api/books/manga/shelf/58"))
        XCTAssertTrue(NativeMangaMockURLProtocol.methods.contains("POST"))
        XCTAssertEqual(store.shelfById[58]?.pinned, true)
        XCTAssertEqual(store.shelfById[58]?.progress?.page, 1)
    }

    @MainActor
    func testAidokuPortedOCRClusteringBorderCropBackgroundComicInfoAndHeatmap() throws {
        // 1) 漫画气泡 OCR 竖排右向左连通聚类 + 最长前缀词典
        let recognizer = ComicTextRecognizer()
        let rightCol = ComicTextRecognizer.OCRObservation(
            text: "ピンポン",
            boundingRect: CGRect(x: 0.72, y: 0.40, width: 0.06, height: 0.24),
            direction: .topToBottom,
            confidence: 0.95,
            characters: [
                .init(text: "ピ", boundingRect: CGRect(x: 0.72, y: 0.58, width: 0.06, height: 0.06)),
                .init(text: "ン", boundingRect: CGRect(x: 0.72, y: 0.52, width: 0.06, height: 0.06)),
                .init(text: "ポ", boundingRect: CGRect(x: 0.72, y: 0.46, width: 0.06, height: 0.06)),
                .init(text: "ン", boundingRect: CGRect(x: 0.72, y: 0.40, width: 0.06, height: 0.06)),
            ]
        )
        let leftCol = ComicTextRecognizer.OCRObservation(
            text: "しよう",
            boundingRect: CGRect(x: 0.64, y: 0.40, width: 0.06, height: 0.24),
            direction: .topToBottom,
            confidence: 0.95,
            characters: [
                .init(text: "し", boundingRect: CGRect(x: 0.64, y: 0.56, width: 0.06, height: 0.08)),
                .init(text: "よ", boundingRect: CGRect(x: 0.64, y: 0.48, width: 0.06, height: 0.08)),
                .init(text: "う", boundingRect: CGRect(x: 0.64, y: 0.40, width: 0.06, height: 0.08)),
            ]
        )
        let farBubble = ComicTextRecognizer.OCRObservation(
            text: "安達",
            boundingRect: CGRect(x: 0.16, y: 0.42, width: 0.06, height: 0.18),
            direction: .topToBottom,
            confidence: 0.95,
            characters: [
                .init(text: "安", boundingRect: CGRect(x: 0.16, y: 0.51, width: 0.06, height: 0.09)),
                .init(text: "達", boundingRect: CGRect(x: 0.16, y: 0.42, width: 0.06, height: 0.09)),
            ]
        )
        recognizer.loadSyntheticObservations([leftCol, farBubble, rightCol])
        let mergedTexts = recognizer.cachedOrderedClusters.map { cluster in
            cluster.map { recognizer.observations[$0].text }.joined()
        }.sorted()
        XCTAssertEqual(mergedTexts, ["ピンポンしよう", "安達"])

        let dictHit = BookOfflineDictionary.shared.lookupPrefix(in: "「我慢しよう」", lang: "ja")
        XCTAssertEqual(dictHit.matched, "我慢")
        XCTAssertEqual(dictHit.entry?.reading, "がまん")

        // 2) 自动裁切大白边与页边智能背景色
        let whiteMarginPage = UIGraphicsImageRenderer(size: CGSize(width: 200, height: 280)).image { ctx in
            UIColor.white.setFill()
            ctx.fill(CGRect(x: 0, y: 0, width: 200, height: 280))
            UIColor.black.setFill()
            ctx.fill(CGRect(x: 36, y: 44, width: 128, height: 192))
        }
        let cropped = ComicBorderCropper.crop(whiteMarginPage)
        XCTAssertLessThan(cropped.size.width, whiteMarginPage.size.width * 0.85)
        XCTAssertLessThan(cropped.size.height, whiteMarginPage.size.height * 0.85)
        if case .solid = ComicPageBackground.choose(for: whiteMarginPage, isLandscape: false) {
            // 白边纯色页应命中纯色延展背景
        } else {
            XCTFail("Expected solid edge background for uniform white-margin page")
        }

        // 3) ComicInfo.xml 与文件名卷话编号解析
        let xml = """
        <ComicInfo><Series>安達としまむら</Series><Title>第3巻</Title><Number>3</Number><Manga>YesAndRightToLeft</Manga></ComicInfo>
        """
        let ci = try XCTUnwrap(ComicInfo.load(xmlString: xml))
        XCTAssertEqual(ci.series, "安達としまむら")
        XCTAssertEqual(ci.title, "第3巻")
        XCTAssertTrue(ci.isRightToLeft)
        XCTAssertEqual(ComicFileNameParser.parseVolumeNumber(from: "安達としまむら 第03巻.cbz"), 3)
        XCTAssertEqual(ComicFileNameParser.parseChapterNumber(from: "第12.5話.cbz"), 12.5)

        // 4) 52 周热力图周首对齐与分钟统计
        let fmt = DateFormatter()
        fmt.locale = Locale(identifier: "en_US_POSIX")
        fmt.timeZone = Calendar.current.timeZone
        fmt.dateFormat = "yyyy-MM-dd"
        let today = Calendar.current.startOfDay(for: Date())
        let todayStr = fmt.string(from: today)
        let heat = ReadingHeatmapData.from(
            daily: [BookReadingStats.DailyPoint(day: todayStr, seconds: 1800)],
            referenceDate: today
        )
        XCTAssertGreaterThanOrEqual(heat.totalDays, 365)
        XCTAssertEqual(heat.activeDaysCount, 1)
        XCTAssertEqual(heat.minutes.last, 30)

        // 5) 服务端 /api/books/stats 的 date / highlights_count 键名兼容回归
        let statsJSON = Data(#"{"ok":true,"total_seconds":34200,"streak_days":7,"highlights_count":12,"daily":[{"date":"2026-12-13","seconds":1800,"minutes":30.0}]}"#.utf8)
        let statsDecoder = JSONDecoder()
        statsDecoder.keyDecodingStrategy = .convertFromSnakeCase
        let decodedStats = try statsDecoder.decode(BookReadingStats.self, from: statsJSON)
        XCTAssertEqual(decodedStats.totalHighlights, 12)
        XCTAssertEqual(decodedStats.daily.first?.day, "2026-12-13")
        XCTAssertEqual(decodedStats.daily.first?.seconds, 1800)
    }

    @MainActor
    func testListeningLoopAndSleepBoundary() {
        let player = BookTTSPlayer()
        player.toggleSentenceLoop()
        XCTAssertTrue(player.sentenceLoop)
        player.toggleSleepAtChapterEnd()
        XCTAssertFalse(player.sentenceLoop)
        XCTAssertTrue(player.sleepAtChapterEnd)
        player.toggleSentenceLoop()
        XCTAssertFalse(player.sleepAtChapterEnd)
        player.stop()
        XCTAssertFalse(player.sentenceLoop)
    }

    @MainActor
    func testListeningProgressFollowsTheCurrentChapter() {
        let player = BookTTSPlayer()
        player.sentencesSnapshot = [3, 3, 7, 11].enumerated().map { i, paragraph in
            ReaderTTSSentence(id: i, pIdx: paragraph, start: 0, end: 200, text: String(repeating: "文", count: 200))
        }
        XCTAssertEqual(player.totalParagraphs, 3)
        XCTAssertEqual(player.estimatedRemainingMinutes, 3)
        player.currentIndex = 2
        XCTAssertEqual(player.currentParagraphOrdinal, 2)
        XCTAssertEqual(player.estimatedRemainingMinutes, 2)
        player.rate = 2
        XCTAssertEqual(player.estimatedRemainingMinutes, 1)
        player.sentencesSnapshot.removeAll()
        XCTAssertEqual(player.estimatedRemainingMinutes, 0)
        XCTAssertEqual(player.currentParagraphOrdinal, 0)
    }

    private func tempStore() -> (BookLocalStore, URL) {
        let base = FileManager.default.temporaryDirectory.appendingPathComponent("books-\(UUID().uuidString)", isDirectory: true)
        let store = BookLocalStore(
            root: base.appendingPathComponent("Documents/HakoniwaBooks", isDirectory: true),
            coversDir: base.appendingPathComponent("Caches/BookCovers", isDirectory: true),
            pendingURL: base.appendingPathComponent("Support/pending.json")
        )
        return (store, base)
    }

    private func zipBytes(_ extra: Int = 64) -> Data {
        Data([0x50, 0x4B, 0x03, 0x04]) + Data(repeating: 0x20, count: extra)
    }

    private func writeTemp(_ data: Data) -> URL {
        let url = FileManager.default.temporaryDirectory.appendingPathComponent("dl-\(UUID().uuidString).tmp")
        try? data.write(to: url)
        return url
    }

    // MARK: - 本机永久书库

    func testDefaultRootLivesInDocumentsNotCachesAndSkipsBackup() throws {
        let store = BookLocalStore()
        let docs = FileManager.default.urls(for: .documentDirectory, in: .userDomainMask)[0]
        XCTAssertEqual(store.root.deletingLastPathComponent().standardizedFileURL, docs.standardizedFileURL)
        XCTAssertEqual(store.root.lastPathComponent, "HakoniwaBooks")
        XCTAssertFalse(store.root.path.contains("/Caches/"), "书不能放进会被系统驱逐的 Caches")
        let values = try store.root.resourceValues(forKeys: [.isExcludedFromBackupKey])
        XCTAssertEqual(values.isExcludedFromBackup, true)
        XCTAssertEqual(store.localURL(for: 12, ext: "EPUB").lastPathComponent, "12.epub")
        XCTAssertEqual(store.localURL(for: 3, ext: "").lastPathComponent, "3.epub")
        XCTAssertEqual(store.localURL(for: 3, ext: "../x").lastPathComponent, "3.x", "扩展名里的路径字符要剥掉")
    }

    func testInstallValidatesAndMovesAtomicallyThenDeleteRemoves() throws {
        let (store, _) = tempStore()
        XCTAssertFalse(store.isDownloaded(bookId: 1, ext: "epub"))
        let url = try store.install(tempFile: writeTemp(zipBytes()), bookId: 1, ext: "epub")
        XCTAssertTrue(store.isDownloaded(bookId: 1, ext: "epub"))
        XCTAssertEqual(url, store.localURL(for: 1, ext: "epub"))
        XCTAssertEqual(store.localSize(bookId: 1, ext: "epub"), 68)
        XCTAssertEqual(try url.resourceValues(forKeys: [.isExcludedFromBackupKey]).isExcludedFromBackup, true)
        XCTAssertFalse(FileManager.default.fileExists(atPath: url.path + ".part"), ".part 换上后不能留着")
        XCTAssertEqual(store.totalSize(), 68)

        // 覆盖一份新的：原子替换
        _ = try store.install(tempFile: writeTemp(zipBytes(200)), bookId: 1, ext: "epub")
        XCTAssertEqual(store.localSize(bookId: 1, ext: "epub"), 204)

        store.deleteLocal(bookId: 1, ext: "epub")
        XCTAssertFalse(store.isDownloaded(bookId: 1, ext: "epub"))
    }

    func testInstallRejectsHTMLErrorPageAndKeepsExistingBook() throws {
        let (store, _) = tempStore()
        _ = try store.install(tempFile: writeTemp(zipBytes()), bookId: 5, ext: "epub")
        let html = Data("<!DOCTYPE html><html><body>login</body></html>".utf8)
        XCTAssertThrowsError(try store.install(tempFile: writeTemp(html), bookId: 5, ext: "epub")) { err in
            XCTAssertEqual(err as? BookLocalError, .htmlPage)
        }
        XCTAssertEqual(store.localSize(bookId: 5, ext: "epub"), 68, "错误页不能把已存好的书顶掉")
        XCTAssertThrowsError(try store.install(tempFile: writeTemp(Data()), bookId: 6, ext: "epub"))
        XCTAssertFalse(store.isDownloaded(bookId: 6, ext: "epub"))
    }

    func testValidateKnowsEachFormatSignature() {
        XCTAssertNoThrow(try BookLocalStore.validate(head: zipBytes(), ext: "epub"))
        XCTAssertNoThrow(try BookLocalStore.validate(head: zipBytes(), ext: "cbz"))
        XCTAssertThrowsError(try BookLocalStore.validate(head: Data("hello world".utf8), ext: "epub"))
        var mobi = Data(repeating: 0, count: 60)
        mobi.append(Data("BOOKMOBI".utf8))
        XCTAssertNoThrow(try BookLocalStore.validate(head: mobi, ext: "azw3"))
        XCTAssertThrowsError(try BookLocalStore.validate(head: zipBytes(), ext: "mobi"))
        XCTAssertNoThrow(try BookLocalStore.validate(head: Data("<?xml version=\"1.0\"?><FictionBook>".utf8), ext: "fb2"))
        XCTAssertThrowsError(try BookLocalStore.validate(head: Data("  <html><head>".utf8), ext: "fb2"))
        XCTAssertThrowsError(try BookLocalStore.validate(head: Data("{\"error\":\"not_found\"}".utf8), ext: "epub"))
    }

    // MARK: - 离线进度队列

    private func progress(_ id: Int, cfi: String, secs: Double, at: TimeInterval = 0) -> PendingBookProgress {
        PendingBookProgress(bookId: id, cfi: cfi, fraction: 0.3, chapterTitle: "第一章", pendingSeconds: secs,
                            prefs: nil, updatedAt: Date(timeIntervalSince1970: 1_800_000_000 + at))
    }

    func testPendingQueueMergesLatestPositionAndSumsSecondsAcrossRestarts() {
        let (store, base) = tempStore()
        store.enqueue(progress(1, cfi: "epubcfi(/6/4!/4/2)", secs: 40))
        var later = progress(1, cfi: "epubcfi(/6/8!/4/2)", secs: 25, at: 60)
        later.fraction = 0.42
        store.enqueue(later)
        store.enqueue(progress(2, cfi: "", secs: 10))      // 只有时长：不覆盖位置

        let reopened = BookLocalStore(
            root: base.appendingPathComponent("Documents/HakoniwaBooks", isDirectory: true),
            coversDir: base.appendingPathComponent("Caches/BookCovers", isDirectory: true),
            pendingURL: base.appendingPathComponent("Support/pending.json")
        )
        let all = reopened.pendingProgress()
        XCTAssertEqual(all.count, 2)
        XCTAssertEqual(all[1]?.cfi, "epubcfi(/6/8!/4/2)")
        XCTAssertEqual(all[1]?.fraction, 0.42)
        XCTAssertEqual(all[1]?.pendingSeconds, 65)
        XCTAssertEqual(all[1]?.updatedAt, Date(timeIntervalSince1970: 1_800_000_060))
    }

    func testAcknowledgeOnlyClearsWhatWasSent() {
        let (store, _) = tempStore()
        let sent = progress(1, cfi: "a", secs: 30)
        store.enqueue(sent)
        store.acknowledge(sent, seconds: 30)
        XCTAssertNil(store.pendingProgress()[1], "全报完就清掉")

        store.enqueue(progress(1, cfi: "a", secs: 30))
        // 报的过程中又翻了一页
        store.enqueue(progress(1, cfi: "b", secs: 5))
        store.acknowledge(sent, seconds: 30)
        XCTAssertEqual(store.pendingProgress()[1]?.cfi, "b")
        XCTAssertEqual(store.pendingProgress()[1]?.pendingSeconds, 5)
    }

    func testReportBodyMatchesServerContractAndCapsSeconds() {
        var p = progress(9, cfi: "epubcfi(/6/2)", secs: 9000)
        p.prefs = BookPrefs()
        p.fraction = 1.7
        XCTAssertEqual(p.reportableSeconds, 7200, "服务端单次只认 1…7200 秒")
        let body = p.body(seconds: p.reportableSeconds)
        XCTAssertEqual(body["client"] as? String, "ios")
        XCTAssertEqual(body["session_seconds"] as? Int, 7200)
        XCTAssertEqual(body["fraction"] as? Double, 1.0)
        XCTAssertEqual(body["chapter_title"] as? String, "第一章")
        XCTAssertEqual((body["prefs"] as? [String: Any])?["theme"] as? String, "auto")
    }

    // MARK: - 契约解码（与 hakoniwa/books.py 同形）

    func testLibraryDecodesServerShape() throws {
        let json = """
        {"ok": true, "books": [{"id": 1, "zlib_ref": "1:abc", "title": "金閣寺", "authors": "三島由紀夫", "extension": "EPUB",
          "file_size": 1075561, "file_exists": true, "download_url": "/api/books/1/file", "weread_status": "sent",
          "cover_url": "/api/books/1/cover", "readable": true,
          "reading": {"cfi": "epubcfi(/6/10)", "fraction": 0.25, "chapter_title": "第二章", "last_read_at": "2026-12-07T10:00:00+09:00",
                      "total_seconds": 600, "highlights_count": 3}},
         {"id": 2, "title": "x", "extension": "pdf", "reading": {}}]}
        """
        let env = try LifeJSON.decode(BookLibraryEnvelope.self, from: Data(json.utf8))
        XCTAssertEqual(env.books.count, 2)
        let b = env.books[0]
        XCTAssertEqual(b.fileExtension, "epub")
        XCTAssertEqual(b.localExt, "epub")
        XCTAssertTrue(b.openableInReader)
        XCTAssertTrue(b.wereadSent)
        XCTAssertEqual(b.reading.chapterTitle, "第二章")
        XCTAssertEqual(b.reading.highlightsCount, 3)
        XCTAssertEqual(b.coverUrl, "/api/books/1/cover")
        XCTAssertTrue(env.books[1].openableInReader, "PDF 现由原生 PDFKit 承载直读")
        XCTAssertTrue(env.books[1].isPDFFile)
    }

    func testReadingEnvelopeDecodesPrefsAndHighlights() throws {
        let json = """
        {"ok": true, "book": {"id": 1, "title": "金閣寺", "extension": "epub"},
         "state": {"book_id": 1, "cfi": "epubcfi(/6/12)", "fraction": 0.5, "chapter_title": "三",
                   "total_seconds": 30, "prefs": {"theme": "night", "font": 300, "flow": "scrolled", "extra": 1}},
         "highlights": [{"id": 4, "book_id": 1, "cfi": "epubcfi(/6/12!/4/2,/1:0,/1:5)", "quote": "美しい", "note": "",
                         "chapter_title": "三", "color": "rose", "created_at": "2026-12-07T10:00:00+09:00"}]}
        """
        let env = try LifeJSON.decode(BookReadingEnvelope.self, from: Data(json.utf8))
        XCTAssertEqual(env.state.prefs.theme, .night)
        XCTAssertEqual(env.state.prefs.font, 180, "字号夹在 75…180")
        XCTAssertEqual(env.state.prefs.flow, .scrolled)
        XCTAssertEqual(env.state.prefs.face, .book)
        XCTAssertEqual(env.highlights.first?.color, "rose")
        XCTAssertEqual(env.highlights.first?.bookId, 1)

        let empty = try LifeJSON.decode(BookReadingEnvelope.self, from: Data(#"{"state": {"prefs": {}}, "highlights": []}"#.utf8))
        XCTAssertEqual(empty.state.prefs, BookPrefs())
    }

    func testReadingRoundTripsWebPreferencesAndBookmarks() throws {
        let json = """
        {"state":{"prefs":{"theme":"sepia","font":120,"face":"mincho","lineHeight":2.0,"margin":"wide",
                           "writingMode":"horizontal","flow":"scrolled","turnMode":"ltr",
                           "furiganaStyle":"subtle","pageTransition":"curl"}},
         "bookmarks":[{"id":42,"cfi":"epubcfi(/6/4)","fraction":0.3,"chapter_title":"三","excerpt":"金閣"}]}
        """
        let reading = try LifeJSON.decode(BookReadingEnvelope.self, from: Data(json.utf8))
        XCTAssertEqual(reading.bookmarks.first?.chapterTitle, "三")
        XCTAssertEqual(reading.bookmarks.first?.excerpt, "金閣")
        let prefs = reading.state.prefs
        XCTAssertEqual(prefs.face, .mincho)
        XCTAssertEqual(prefs.margin, .wide)
        XCTAssertEqual(prefs.lineHeight, 2)
        XCTAssertEqual(prefs.writingMode, .horizontal)
        XCTAssertEqual(prefs.turnMode, .ltr)
        XCTAssertEqual(prefs.furiganaStyle, .subtle)
        XCTAssertEqual(prefs.pageTransition, .curl)
        let serialized = try JSONSerialization.data(withJSONObject: prefs.jsonObject)
        XCTAssertEqual(try LifeJSON.decode(BookPrefs.self, from: serialized), prefs)

        // 未知旧值自动优雅兜底
        let fallback = try LifeJSON.decode(BookPrefs.self, from: Data(#"{"furiganaStyle":"unknown","pageTransition":"magic"}"#.utf8))
        XCTAssertEqual(fallback.furiganaStyle, .blend)
        XCTAssertEqual(fallback.pageTransition, .slide)
    }

    func testOfflineAckPreservesNewPreferencesAtSameLocation() {
        let (store, _) = tempStore()
        var sent = progress(8, cfi: "same", secs: 10)
        sent.prefs = BookPrefs()
        store.enqueue(sent)
        var newer = progress(8, cfi: "same", secs: 0, at: 1)
        newer.prefs = BookPrefs()
        newer.prefs?.writingMode = .horizontal
        newer.prefs?.turnMode = .ltr
        store.enqueue(newer)
        store.acknowledge(sent, seconds: 10)
        XCTAssertEqual(store.pendingProgress()[8]?.prefs, newer.prefs)
        XCTAssertEqual(store.pendingProgress()[8]?.pendingSeconds, 0)
    }

    func testTurnActionUsesSameDirectionForTapAndSwipe() throws {
        let url = try XCTUnwrap(BookSchemeHandler().resolve(path: "/books-core.js"))
        let src = try String(contentsOf: url, encoding: .utf8)
        let start = try XCTUnwrap(src.range(of: "export function turnAction("))
        let end = try XCTUnwrap(src.range(of: "\n}", range: start.upperBound..<src.endIndex))
        let fn = String(src[start.lowerBound..<end.upperBound]).replacingOccurrences(of: "export ", with: "")
        let js = try XCTUnwrap(JSContext())
        js.evaluateScript(fn)
        let action = try XCTUnwrap(js.objectForKeyedSubscript("turnAction"))
        for (dir, mode, next) in [
            ("rtl", "book", ["tap-left", "swipe-right"]),
            ("ltr", "book", ["tap-right", "swipe-left"]),
            ("rtl", "ltr", ["tap-right", "swipe-left"]),
        ] {
            for gesture in ["tap-left", "tap-right", "swipe-right", "swipe-left"] {
                XCTAssertEqual(action.call(withArguments: [gesture, dir, mode]).toString(), next.contains(gesture) ? "next" : "prev")
            }
        }
    }

    func testMultipartAndBookMutationDecoding() throws {
        let source = writeTemp(zipBytes())
        let target = writeTemp(Data())
        defer {
            try? FileManager.default.removeItem(at: source)
            try? FileManager.default.removeItem(at: target)
        }
        try BookLocalStore.writeMultipart(source: source, filename: "金閣寺.epub", to: target, boundary: "book-test")
        let data = try Data(contentsOf: target)
        XCTAssertTrue(data.starts(with: Data("--book-test\r\nContent-Disposition: form-data; name=\"file\"; filename=\"金閣寺.epub\"\r\n".utf8)))
        XCTAssertNotNil(data.range(of: zipBytes()))
        let closing = Data("\r\n--book-test--\r\n".utf8)
        XCTAssertEqual(data.suffix(closing.count), closing)
        let upload = try LifeJSON.decode(BookUploadEnvelope.self, from: Data(#"{"ok":true,"reused":true,"book":{"id":14,"extension":"epub"}}"#.utf8))
        XCTAssertEqual(upload.book.id, 14)
        XCTAssertTrue(upload.reused)
        let deletion = try LifeJSON.decode(BookDeleteEnvelope.self, from: Data(#"{"ok":true,"id":14,"removed_file":true}"#.utf8))
        XCTAssertEqual(deletion.id, 14)
        XCTAssertTrue(deletion.removedFile)
    }

    // MARK: - hakoniwa-book:// 离线 scheme

    func testSchemeResolvesBundleAndBookPathsAndRefusesTraversal() {
        let (store, base) = tempStore()
        let handler = BookSchemeHandler(bundleRoot: base.appendingPathComponent("App.app"), store: store)
        XCTAssertEqual(handler.resolve(path: "/reader-bridge.html")?.lastPathComponent, "reader-bridge.html")
        XCTAssertEqual(handler.resolve(path: "/books-core.js")?.lastPathComponent, "books-core.js")
        XCTAssertEqual(handler.resolve(path: "/foliate-js/vendor/zip.js")?.path,
                       base.appendingPathComponent("App.app/foliate-js/vendor/zip.js").path)
        XCTAssertEqual(handler.resolve(path: "/book/7.epub"), store.localURL(for: 7, ext: "epub"))
        XCTAssertNil(handler.resolve(path: "/foliate-js/../../Documents/secret"))
        XCTAssertNil(handler.resolve(path: "/book/../7.epub"))
        XCTAssertNil(handler.resolve(path: "/book/abc.epub"))
        XCTAssertNil(handler.resolve(path: "/etc/passwd"))
        XCTAssertEqual(BookSchemeHandler.bookURL(bookId: 7, ext: "EPUB").absoluteString, "hakoniwa-book://app/book/7.epub")
    }

    func testSchemeBundleActuallyShipsUpstreamFoliate() throws {
        let handler = BookSchemeHandler()
        let view = try XCTUnwrap(handler.resolve(path: "/foliate-js/view.js"))
        XCTAssertTrue(FileManager.default.fileExists(atPath: view.path), "foliate-js 要作为资源目录打进 App 包")
        XCTAssertTrue(FileManager.default.fileExists(atPath: handler.resolve(path: "/foliate-js/paginator.js")!.path))
        XCTAssertTrue(FileManager.default.fileExists(atPath: handler.resolve(path: "/foliate-js/vendor/zip.js")!.path))
        let bridge = try String(contentsOf: XCTUnwrap(handler.resolve(path: "/reader-bridge.html")), encoding: .utf8)
        XCTAssertTrue(bridge.contains("import './foliate-js/view.js'"))
        XCTAssertTrue(bridge.contains("from './books-core.js'"))
        let core = try XCTUnwrap(handler.resolve(path: "/books-core.js"))
        XCTAssertTrue(FileManager.default.fileExists(atPath: core.path), "books-core.js 要与 Web 端同源打进 App 包")
        let upstream = try String(contentsOf: handler.resolve(path: "/foliate-js/UPSTREAM.txt")!, encoding: .utf8)
        XCTAssertTrue(upstream.contains("78914aef"))
    }

    func testRangeParsingAndMime() {
        XCTAssertEqual(BookSchemeHandler.parseRange("bytes=0-3", length: 100), 0...3)
        XCTAssertEqual(BookSchemeHandler.parseRange("bytes=90-", length: 100), 90...99)
        XCTAssertEqual(BookSchemeHandler.parseRange("bytes=-10", length: 100), 90...99)
        XCTAssertEqual(BookSchemeHandler.parseRange("bytes=50-500", length: 100), 50...99)
        XCTAssertNil(BookSchemeHandler.parseRange("bytes=200-", length: 100))
        XCTAssertNil(BookSchemeHandler.parseRange("bytes=5-1", length: 100))
        XCTAssertNil(BookSchemeHandler.parseRange("bytes=0-1,4-5", length: 100))
        XCTAssertNil(BookSchemeHandler.parseRange(nil, length: 100))
        XCTAssertTrue(BookSchemeHandler.mimeType(forExtension: "js").hasPrefix("text/javascript"))
        XCTAssertEqual(BookSchemeHandler.mimeType(forExtension: "epub"), "application/epub+zip")
    }

    func testPeekCardL1DropsReadingAlreadyShownInTitle() {
        // 2026-12-09 模拟器实拍：「暮し くらし · 动词 · N3」下面释义又写「くらし · 生活；度日」
        let dup = BookLookupEntry(surface: "暮し", reading: "くらし", l1: "くらし · 生活；度日；谋生")
        XCTAssertEqual(dup.l1WithoutReadingPrefix, "生活；度日；谋生")
        // 读音等于词面（假名词）时标题行不显示读音，L1 原样保留
        let kana = BookLookupEntry(surface: "すべて", reading: "すべて", l1: "すべて · 全部")
        XCTAssertEqual(kana.l1WithoutReadingPrefix, "すべて · 全部")
        // 只有读音没有释义时不能剥成空串
        let bare = BookLookupEntry(surface: "無縁", reading: "むえん", l1: "むえん（名词）")
        XCTAssertEqual(bare.l1WithoutReadingPrefix, "むえん（名词）")
    }

    func testReaderEventParsing() {
        XCTAssertEqual(ReaderEvent.parse(["type": "bridgeReady"]), .bridgeReady)
        XCTAssertEqual(ReaderEvent.parse(["type": "tap", "zone": "center"]), .tap(center: true))
        XCTAssertEqual(ReaderEvent.parse(["type": "edgeTap", "zone": "left"]), .edgeTap(left: true))
        XCTAssertEqual(ReaderEvent.parse(["type": "edgeTap", "zone": "right"]), .edgeTap(left: false))
        XCTAssertEqual(ReaderEvent.parse(["type": "selectionState", "active": true]), .selectionState(active: true))
        XCTAssertEqual(ReaderEvent.parse(["type": "selectionState", "active": false]), .selectionState(active: false))
        XCTAssertEqual(
            ReaderEvent.parse(["type": "relocate", "cfi": "c", "fraction": 0.5, "chapterTitle": "一", "pageLabel": "", "tocHref": "t.xhtml"]),
            .relocate(cfi: "c", fraction: 0.5, chapterTitle: "一", pageLabel: "", tocHref: "t.xhtml")
        )
        XCTAssertEqual(
            ReaderEvent.parse(["type": "relocate", "cfi": "c", "fraction": 0.5, "chapterTitle": "", "pageLabel": "", "tocHref": "", "selecting": true]),
            .relocate(cfi: "c", fraction: 0.5, chapterTitle: "", pageLabel: "", tocHref: "", selecting: true),
            "选字引起的定位要带上 selecting，原生侧不能把选区清掉"
        )
        let sel = ReaderEvent.parse(["type": "selection", "cfi": "c", "quote": "金閣", "chapterTitle": "一",
                                     "rect": ["x": 1, "y": 2, "width": 3, "height": 4]])
        XCTAssertEqual(sel, .selection(ReaderSelection(cfi: "c", quote: "金閣", chapterTitle: "一", rect: CGRect(x: 1, y: 2, width: 3, height: 4))))
        XCTAssertNil(ReaderEvent.parse(["type": "selection", "cfi": "", "quote": ""]))
        XCTAssertNil(ReaderEvent.parse("garbage"))
    }

    // MARK: - 入口与深链

    @MainActor
    func testDeepLinksOpenShelfAndBook() {
        let model = ShuxiModel()
        model.books.library = [LibraryBook(id: 1, title: "金閣寺")]
        model.handleDeepLink(URL(string: "shuxi://books/1")!)
        XCTAssertEqual(model.books.activeReader?.id, 1)

        model.books.activeReader = nil
        model.handleDeepLink(URL(string: "shuxi://books")!)
        XCTAssertNil(model.books.activeReader)
        XCTAssertEqual(model.selectedTab, .shelf)
    }

    @MainActor
    func testContinueBookPicksLatestUnfinishedReadable() {
        let store = BooksStore(local: tempStore().0)
        var a = LibraryBook(id: 1, title: "a"); a.reading.lastReadAt = "2026-12-06T10:00:00+09:00"; a.reading.fraction = 0.4
        var b = LibraryBook(id: 2, title: "b"); b.reading.lastReadAt = "2026-12-07T10:00:00+09:00"; b.reading.fraction = 1.0
        var c = LibraryBook(id: 3, title: "c"); c.reading.lastReadAt = "2026-12-07T09:00:00+09:00"; c.reading.fraction = 0.2
        let d = LibraryBook(id: 4, title: "d")
        store.library = [a, b, c, d]
        XCTAssertEqual(store.continueBook?.id, 3, "读完的不算，选最近读过的那本")
    }

    // MARK: - 回归：进度补传不能被调用方的取消连带取消（2026-12-07 模拟器实测 PUT 全部 -999）

    @MainActor
    func testProgressUploadSurvivesCancelledCaller() async throws {
        let bookId = 990_001
        BooksProgressURLProtocol.reset()
        let config = URLSessionConfiguration.ephemeral
        config.protocolClasses = [BooksProgressURLProtocol.self]
        let (store, dir) = tempStore()
        defer { try? FileManager.default.removeItem(at: dir) }
        let model = ShuxiModel(books: BooksStore(local: store), snapshotCache: LocalSnapshotCache(directory: dir))
        model.client = try LifeClient(server: "https://books.test", key: "k", sessionToken: nil, session: URLSession(configuration: config))
        defer { model.books.local.removePending(bookId: bookId) }

        let p = PendingBookProgress(bookId: bookId, cfi: "epubcfi(/6/2)", fraction: 0.1, chapterTitle: "一",
                                    pendingSeconds: 12, prefs: nil, updatedAt: Date())
        // 翻页防抖任务在保存途中被下一次翻页取消：补传仍要发出去
        let caller = Task { @MainActor () -> Task<Void, Never> in
            withUnsafeCurrentTask { $0?.cancel() }
            return model.reportBookProgress(p)
        }
        await caller.value.value

        XCTAssertEqual(BooksProgressURLProtocol.paths, ["/api/books/\(bookId)/reading"])
        XCTAssertEqual(BooksProgressURLProtocol.methods, ["PUT"])
        XCTAssertNil(model.books.local.pendingProgress()[bookId], "报上去后本机队列清掉")
    }

    // MARK: - 跨语言认知增强解码、缓存隔离与 TXT 支持（2026-12-08）

    func testTxtBookOpensAsVirtualEpub() {
        let txtBook = LibraryBook(id: 22, title: "随笔笔记", fileExtension: "txt", readable: true)
        XCTAssertEqual(txtBook.localExt, "txt")
        XCTAssertEqual(txtBook.readerExt, "epub")
        XCTAssertTrue(txtBook.openableInReader)
    }

    func testEnhancementAndExplainDecodeRealSnakeCaseWithOmittedOptionalFields() throws {
        let enhJSON = """
        {
          "ok": true,
          "book_id": 7,
          "chapter_index": 0,
          "chapter_title": "第一章 岬と金閣",
          "language": "ja",
          "genre": "literature",
          "inline_cues": [
            {
              "id": "cue:0:ja.genitive:1",
              "kind": "syntax_trap",
              "surface": "権力者の媚び",
              "sentence": "権力者の媚びを帯びた微笑",
              "pattern_key": "ja.genitive_agent_patient",
              "l1": "警惕施受方向",
              "l2": "权力者流露出的谄笑"
            }
          ],
          "furigana_cues": [
            {
              "surface": "異化",
              "lemma": "異化",
              "reading": "いか",
              "meaning_known": true
            }
          ],
          "lookup": {
            "権力者の媚び": {
              "target_kind": "grammar",
              "target_key": "ja.genitive_agent_patient",
              "lang": "ja",
              "surface": "権力者の媚び",
              "l1": "权力者流露的媚态",
              "l2": "N1のN2施事结构"
            },
            "初対面": {
              "target_kind": "lexicon",
              "target_key": "初対面",
              "lang": "ja",
              "surface": "初対面",
              "reading": "しょたいめん",
              "l1": "已熟知（本人纠偏锁定）",
              "user_locked": true
            }
          },
          "spoiler_boundary": {
            "book_id": 7,
            "current_chapter": 0,
            "spoiler_mode": "protect",
            "reading_pattern": "sequential",
            "allowed_chapters": [0],
            "chapter_count": 3,
            "fence_active": true
          }
        }
        """
        let enh = try LifeJSON.decode(BookChapterEnhancement.self, from: Data(enhJSON.utf8))
        XCTAssertTrue(enh.ok)
        XCTAssertEqual(enh.bookId, 7)
        XCTAssertEqual(enh.inlineCues.first?.patternKey, "ja.genitive_agent_patient")
        XCTAssertEqual(enh.inlineCues.first?.l3, "")
        XCTAssertEqual(enh.furiganaCues.first?.meaningKnown, true)
        XCTAssertEqual(enh.spoilerBoundary.allowedChapters, [0])

        let grammarHit = enh.match(quote: "権力者の媚びを帯びた")
        XCTAssertEqual(grammarHit?.targetKind, "grammar")
        XCTAssertEqual(grammarHit?.userLocked, false)
        XCTAssertEqual(grammarHit?.l3, "")

        let lockedHit = enh.match(quote: "初対面")
        XCTAssertEqual(lockedHit?.userLocked, true)
        XCTAssertEqual(lockedHit?.reading, "しょたいめん")

        // 长句划选不得被 3 字单词词条劫持
        let longSent = "しかし初対面の瞬間に感じた疎外感は清らかであり、私の胸に長く残った。"
        XCTAssertNil(enh.match(quote: longSent))

        let explainFenceJSON = """
        {
          "ok": true,
          "blocked_by_spoiler_fence": true,
          "source": "spoiler_fence",
          "entry": {
            "target_kind": "fence",
            "target_key": "spoiler_fence",
            "surface": "真犯人",
            "l1": "该章节尚在防剧透保护范围内"
          }
        }
        """
        let fenceEnv = try LifeJSON.decode(BookExplainEnvelope.self, from: Data(explainFenceJSON.utf8))
        XCTAssertTrue(fenceEnv.blockedBySpoilerFence)
        XCTAssertEqual(fenceEnv.source, "spoiler_fence")
        XCTAssertEqual(fenceEnv.entry.targetKind, "fence")
    }

    func testEnhancementLocalStoreIsolatesSpoilerAndAidModes() {
        let (store, _) = tempStore()
        var unlockedEnh = BookChapterEnhancement(
            ok: true, bookId: 9, chapterIndex: 2,
            inlineCues: [BookEnhancementCue(id: "c1", surface: "结局真相", l1: "仅解锁可见")],
            spoilerBoundary: BookSpoilerBoundary(bookId: 9, currentChapter: 0, spoilerMode: "unlocked", fenceActive: false)
        )
        store.saveEnhancement(unlockedEnh, bookId: 9, aidMode: "adaptive", furiganaMode: "smart", spoilerMode: "unlocked")

        XCTAssertNil(
            store.loadEnhancement(bookId: 9, chapter: 2, aidMode: "adaptive", furiganaMode: "smart", spoilerMode: "protect"),
            "切回防剧透保护模式后绝不能命中 unlocked 缓存"
        )
        XCTAssertNil(
            store.loadEnhancement(bookId: 9, chapter: 2, aidMode: "off", furiganaMode: "smart", spoilerMode: "unlocked")
        )
        let loaded = store.loadEnhancement(bookId: 9, chapter: 2, aidMode: "adaptive", furiganaMode: "smart", spoilerMode: "unlocked")
        XCTAssertEqual(loaded?.inlineCues.first?.surface, "结局真相")

        unlockedEnh.chapterIndex = 0
        store.saveEnhancement(unlockedEnh, bookId: 9, aidMode: "adaptive", furiganaMode: "all", spoilerMode: "protect")
        XCTAssertNotNil(store.loadEnhancement(bookId: 9, chapter: 0, aidMode: "adaptive", furiganaMode: "all", spoilerMode: "protect"))
    }

    func testCognitionReaderEventsParse() {
        let cueCamel = ReaderEvent.parse([
            "type": "cueTap",
            "cue": ["id": "c1", "surface": "媚び", "patternKey": "ja.gen", "l1": "提示"]
        ])
        XCTAssertEqual(cueCamel, .cueTap(BookEnhancementCue(id: "c1", surface: "媚び", patternKey: "ja.gen", l1: "提示")))

        let cueSnake = ReaderEvent.parse([
            "type": "cueTap",
            "cue": ["id": "c2", "surface": "異化", "pattern_key": "concept.alien", "l1": "疏离"]
        ])
        XCTAssertEqual(cueSnake, .cueTap(BookEnhancementCue(id: "c2", surface: "異化", patternKey: "concept.alien", l1: "疏离")))

        XCTAssertEqual(ReaderEvent.parse(["type": "footnote", "text": "鹿苑寺舎利殿"]), .footnote("鹿苑寺舎利殿"))
        XCTAssertEqual(
            ReaderEvent.parse(["type": "chapterContext", "index": 1, "excerpt": "幼時から父は"]),
            .chapterContext(index: 1, excerpt: "幼時から父は")
        )
        XCTAssertEqual(
            ReaderEvent.parse([
                "type": "wordTap",
                "surface": "吃り",
                "sentence": "私は吃りであった。",
                "paragraph": "私は吃りであった。",
                "pIdx": 2,
                "chapterIndex": 0,
            ]),
            .wordTap(ReaderWordTap(surface: "吃り", sentence: "私は吃りであった。", paragraph: "私は吃りであった。", pIdx: 2, chapterIndex: 0))
        )
    }

    func testCognitiveProfileSummaryDecodesCleanly() throws {
        let json = """
        {
          "ok": true,
          "dict_status": {"ready": true, "size_mb": 130.2, "ja_entries": 217506, "en_entries": 172528, "zh_entries": 125565},
          "languages": {
            "ja": {"tracked_words": 39, "kanji_known_reading_gap_count": 2, "user_locked": [{"lemma": "初対面", "note": "已懂"}]},
            "en": {"measured": false, "tracked_words": 0, "note": "尚未采集足够样本"},
            "zh": {"tracked_words": 3}
          },
          "concepts": [{"concept_key": "kant", "label": "康德先验", "domain": "philosophy", "tier": "deep"}],
          "calibration": [{"target_kind": "lexicon", "lang": "ja", "lemma": "権力者", "reading": "けんりょくしゃ", "question": "读音需要注音吗？", "choices": [{"action": "known_reading", "label": "已会读"}]}]
        }
        """
        let prof = try LifeJSON.decode(BookProfileSummary.self, from: Data(json.utf8))
        XCTAssertTrue(prof.dictStatus.ready)
        XCTAssertEqual(prof.dictStatus.jaEntries, 217506)
        XCTAssertEqual(prof.languages.ja.userLocked.first?.lemma, "初対面")
        XCTAssertEqual(prof.languages.en.measured, false)
        XCTAssertEqual(prof.concepts.first?.tier, "deep")
        XCTAssertEqual(prof.calibration.first?.choices.first?.action, "known_reading")
    }

    func testBooksCoreOkuriganaSplittingAndChapterTitleNormalization() throws {
        let url = try XCTUnwrap(BookSchemeHandler().resolve(path: "/books-core.js"))
        let src = try String(contentsOf: url, encoding: .utf8)
        XCTAssertTrue(src.contains("export function installRubySafeCFI("))
        XCTAssertTrue(src.contains("export function splitKanjiKanaSegments("))
        XCTAssertTrue(src.contains("export function normalizeChapterTitle("))

        let normStart = try XCTUnwrap(src.range(of: "export function normalizeChapterTitle("))
        let normEnd = try XCTUnwrap(src.range(of: "\n}", range: normStart.upperBound..<src.endIndex))
        let normFn = String(src[normStart.lowerBound..<normEnd.upperBound]).replacingOccurrences(of: "export ", with: "")
        let js = try XCTUnwrap(JSContext())
        js.evaluateScript(normFn)
        let norm = try XCTUnwrap(js.objectForKeyedSubscript("normalizeChapterTitle"))
        XCTAssertEqual(norm.call(withArguments: ["第　一　章"]).toString(), "第一章")
        XCTAssertEqual(norm.call(withArguments: ["  Chapter  1  "]).toString(), "Chapter 1")
    }

    // MARK: - 100 分移动原生阅读能力回归测试

    func testPermanentEnhancementsAndTxtDeleteCleansVirtualEpub() throws {
        let (store, _) = tempStore()
        let enh = BookChapterEnhancement(bookId: 9, chapterIndex: 2, chapterTitle: "第二章", language: "ja")
        store.saveEnhancement(enh, bookId: 9)
        let url = store.enhancementURL(for: 9)
        XCTAssertTrue(url.path.contains("/Documents/HakoniwaBooks/Enhancements/"))
        XCTAssertEqual(try url.resourceValues(forKeys: [.isExcludedFromBackupKey]).isExcludedFromBackup, true)
        XCTAssertEqual(store.loadEnhancement(bookId: 9, chapter: 2)?.chapterTitle, "第二章")

        // TXT 同时生成本机虚拟 epub 时，deleteLocal("txt") 必须一并清掉 .epub
        _ = try store.install(tempFile: writeTemp(Data("正文内容".utf8)), bookId: 11, ext: "txt")
        _ = try store.install(tempFile: writeTemp(zipBytes()), bookId: 11, ext: "epub")
        XCTAssertTrue(store.isDownloaded(bookId: 11, ext: "epub"))
        store.deleteLocal(bookId: 11, ext: "txt")
        XCTAssertFalse(store.isDownloaded(bookId: 11, ext: "txt"))
        XCTAssertFalse(store.isDownloaded(bookId: 11, ext: "epub"))
    }

    @MainActor
    func testOfflineReopenAfterProgressReceiptAndEditAfterReconnect() async throws {
        let (store, dir) = tempStore()
        defer { try? FileManager.default.removeItem(at: dir) }
        let outbox = BookOutboxStore(url: dir.appendingPathComponent("outbox.json"))
        let model = ShuxiModel(books: BooksStore(local: store, outbox: outbox), snapshotCache: LocalSnapshotCache(directory: dir))
        let config = URLSessionConfiguration.ephemeral
        config.protocolClasses = [BooksProgressURLProtocol.self]
        BooksProgressURLProtocol.reset()
        model.client = try LifeClient(server: "https://books.test", key: "k", sessionToken: nil, session: URLSession(configuration: config))
        let book = LibraryBook(id: 990_002, title: "本機")
        defer { model.books.local.removePending(bookId: book.id) }
        let p = PendingBookProgress(bookId: book.id, cfi: "epubcfi(/6/8)", fraction: 0.42, chapterTitle: "四",
                                    pendingSeconds: 5, prefs: nil, updatedAt: Date())
        await model.reportBookProgress(p).value
        XCTAssertNil(model.books.local.pendingProgress()[book.id])
        XCTAssertEqual(model.localBookReading(book).state.cfi, p.cfi)
        let emptyReply = await model.remoteBookReading(book)
        XCTAssertEqual(emptyReply?.state.cfi, p.cfi, "空的服务端位置不能把下次阅读重置到封面")
        XCTAssertEqual(model.localBookReading(book).state.cfi, p.cfi)
        model.books.syncedHighlights[-9] = 501
        model.books.syncedBookmarks[-10] = 502
        let edited = try await model.updateBookHighlight(bookId: book.id, highlightId: -9, note: "重连后")
        XCTAssertEqual(edited.note, "重连后")
        try await model.deleteBookHighlight(bookId: book.id, highlightId: -9)
        try await model.deleteBookBookmark(bookId: book.id, bookmarkId: -10)
        XCTAssertEqual(BooksProgressURLProtocol.methods, ["PUT", "GET", "PATCH", "DELETE", "DELETE"])
        XCTAssertEqual(BooksProgressURLProtocol.paths.suffix(3), ["/api/books/990002/highlights/501", "/api/books/990002/highlights/501", "/api/books/990002/bookmarks/502"])
    }

    func testOfflineImportBecomesServerBookWithoutLosingPositionOrNotes() {
        let (store, dir) = tempStore()
        defer { try? FileManager.default.removeItem(at: dir) }
        let queue = BookOutboxStore(url: dir.appendingPathComponent("queue.json"))
        XCTAssertEqual(BookSchemeHandler(store: store).resolve(path: "/book/-7.epub"), store.localURL(for: -7, ext: "epub"))
        queue.enqueue(.importLocalBook(opId: "upload", localBookId: -7, localPath: "fixture", filename: "a.epub"))
        queue.enqueue(.addHighlight(opId: "line", localId: -2, bookId: -7, cfi: "c", quote: "雪", chapterTitle: "", color: "sky"))
        queue.enqueue(.updateHighlight(opId: "note", bookId: -7, highlightId: -2, note: "保留", color: nil))
        store.enqueue(PendingBookProgress(bookId: -7, cfi: "c", fraction: 0.4, chapterTitle: "二", pendingSeconds: 30, prefs: nil, updatedAt: Date()))
        store.transferProgress(from: -7, to: 30)
        queue.finishImport(opId: "upload", localId: -7, serverId: 30)
        queue.remapHighlightID(bookId: 30, localId: -2, serverId: 51)
        XCTAssertNil(store.pendingProgress()[-7])
        XCTAssertEqual(store.pendingProgress()[30]?.cfi, "c")
        XCTAssertEqual(queue.count, 2)
        XCTAssertEqual(queue.all().last, .updateHighlight(opId: "note", bookId: 30, highlightId: 51, note: "保留", color: nil))
    }

    func testOutboxCoalescesTempDeleteAndRemapsServerIDs() {
        let dir = FileManager.default.temporaryDirectory.appendingPathComponent("outbox-\(UUID().uuidString)", isDirectory: true)
        let outbox = BookOutboxStore(url: dir.appendingPathComponent("outbox.json"))

        outbox.enqueue(.addHighlight(opId: "op1", localId: -10, bookId: 3, cfi: "c1", quote: "金閣", chapterTitle: "一", color: "amber"))
        outbox.enqueue(.updateHighlight(opId: "op2", bookId: 3, highlightId: -10, note: "美", color: "rose"))
        outbox.remapHighlightID(bookId: 3, localId: -10, serverId: 501)
        outbox.remove(opId: "op1")
        let remaining = outbox.all()
        XCTAssertEqual(remaining.count, 1)
        if case let .updateHighlight(_, _, hid, note, color) = remaining[0] {
            XCTAssertEqual(hid, 501)
            XCTAssertEqual(note, "美")
            XCTAssertEqual(color, "rose")
        } else {
            XCTFail("expected remapped updateHighlight")
        }

        // 未同步的临时划线直接删除时，应抵消 add/update，队列清空
        outbox.enqueue(.addHighlight(opId: "op3", localId: -20, bookId: 3, cfi: "c2", quote: "雪", chapterTitle: "二", color: "sky"))
        outbox.enqueue(.deleteHighlight(opId: "op4", bookId: 3, highlightId: -20))
        XCTAssertEqual(outbox.all().count, 1)
    }

    func testEpubStreamArchiveReadsStoredAndDeflatedEntries() throws {
        // 构造标准最小 ZIP（含 Stored mimetype 与 Deflated chapter.xhtml）
        let mimeBytes = Array("application/epub+zip".utf8)
        let htmlPlain = String(repeating: "<p>金閣寺の美しさについて語る。</p>", count: 20)
        let htmlBytes = Array(htmlPlain.utf8)
        var compBuf = [UInt8](repeating: 0, count: htmlBytes.count + 256)
        let compLen = compression_encode_buffer(&compBuf, compBuf.count, htmlBytes, htmlBytes.count, nil, COMPRESSION_ZLIB)
        XCTAssertGreaterThan(compLen, 0)
        let compBytes = Array(compBuf.prefix(compLen))

        func appendLE16(_ d: inout Data, _ v: UInt16) { d.append(UInt8(v & 0xFF)); d.append(UInt8(v >> 8)) }
        func appendLE32(_ d: inout Data, _ v: UInt32) {
            d.append(UInt8(v & 0xFF)); d.append(UInt8((v >> 8) & 0xFF))
            d.append(UInt8((v >> 16) & 0xFF)); d.append(UInt8((v >> 24) & 0xFF))
        }
        func makeZip(_ files: [(String, UInt16, [UInt8], Int)]) -> Data {
            var out = Data()
            var cd = Data()
            for (name, method, payload, uncomp) in files {
                let nb = Array(name.utf8)
                let off = UInt32(out.count)
                out.append(contentsOf: [0x50, 0x4B, 0x03, 0x04])
                appendLE16(&out, 20); appendLE16(&out, 0); appendLE16(&out, method)
                appendLE16(&out, 0); appendLE16(&out, 0); appendLE32(&out, 0)
                appendLE32(&out, UInt32(payload.count)); appendLE32(&out, UInt32(uncomp))
                appendLE16(&out, UInt16(nb.count)); appendLE16(&out, 0)
                out.append(contentsOf: nb); out.append(contentsOf: payload)

                cd.append(contentsOf: [0x50, 0x4B, 0x01, 0x02])
                appendLE16(&cd, 20); appendLE16(&cd, 20); appendLE16(&cd, 0); appendLE16(&cd, method)
                appendLE16(&cd, 0); appendLE16(&cd, 0); appendLE32(&cd, 0)
                appendLE32(&cd, UInt32(payload.count)); appendLE32(&cd, UInt32(uncomp))
                appendLE16(&cd, UInt16(nb.count)); appendLE16(&cd, 0); appendLE16(&cd, 0)
                appendLE16(&cd, 0); appendLE16(&cd, 0); appendLE32(&cd, 0); appendLE32(&cd, off)
                cd.append(contentsOf: nb)
            }
            let cdOff = UInt32(out.count)
            out.append(cd)
            out.append(contentsOf: [0x50, 0x4B, 0x05, 0x06])
            appendLE16(&out, 0); appendLE16(&out, 0)
            appendLE16(&out, UInt16(files.count)); appendLE16(&out, UInt16(files.count))
            appendLE32(&out, UInt32(cd.count)); appendLE32(&out, cdOff); appendLE16(&out, 0)
            return out
        }

        let zipData = makeZip([
            ("mimetype", 0, mimeBytes, mimeBytes.count),
            ("OEBPS/ch1.xhtml", 8, compBytes, htmlBytes.count),
        ])
        let zipURL = FileManager.default.temporaryDirectory.appendingPathComponent("stream-\(UUID().uuidString).epub")
        try zipData.write(to: zipURL)
        defer { try? FileManager.default.removeItem(at: zipURL) }

        let archive = try XCTUnwrap(BookEpubStreamArchive.open(fileURL: zipURL))
        XCTAssertEqual(String(data: try XCTUnwrap(archive.readEntry(named: "mimetype")), encoding: .utf8), "application/epub+zip")
        XCTAssertEqual(String(data: try XCTUnwrap(archive.readEntry(named: "OEBPS/ch1.xhtml")), encoding: .utf8), htmlPlain)
    }

    func testOfflineSqliteDictionaryLookupAndGzipInstall() throws {
        let dir = FileManager.default.temporaryDirectory.appendingPathComponent("dict-\(UUID().uuidString)", isDirectory: true)
        try FileManager.default.createDirectory(at: dir, withIntermediateDirectories: true)
        defer { try? FileManager.default.removeItem(at: dir) }

        let srcDB = dir.appendingPathComponent("src.db")
        var conn: OpaquePointer?
        XCTAssertEqual(sqlite3_open(srcDB.path, &conn), SQLITE_OK)
        let ddl = """
        CREATE TABLE ja_entries (entry_id TEXT PRIMARY KEY, headword TEXT, reading TEXT, is_common INTEGER, freq_rank INTEGER, jlpt TEXT, pos TEXT, senses_zh TEXT, senses_en TEXT, sense_notes TEXT, variant_note TEXT, verb_pair_note TEXT);
        CREATE TABLE ja_forms (form TEXT, entry_id TEXT, is_kana INTEGER, is_common INTEGER);
        CREATE TABLE ja_contrast (entry_id TEXT PRIMARY KEY, cn_word TEXT, summary TEXT, note TEXT, register TEXT, collocation TEXT, pitfall TEXT);
        CREATE TABLE en_entries (word TEXT PRIMARY KEY, display_word TEXT, phonetic TEXT, gloss_zh TEXT, definition_en TEXT, pos TEXT, collins INTEGER, oxford INTEGER, tag TEXT, bnc INTEGER, frq INTEGER, exchange TEXT);
        CREATE TABLE zh_entries (headword TEXT, traditional TEXT, pinyin TEXT, gloss TEXT);
        INSERT INTO ja_entries VALUES ('1', '遠慮', 'えんりょ', 1, 500, 'N3', '["noun"]', '["客气；顾忌"]', '["restraint"]', '[]', '', '');
        INSERT INTO ja_forms VALUES ('遠慮', '1', 0, 1);
        INSERT INTO en_entries VALUES ('resilient', 'resilient', 'rɪˈzɪljənt', '有弹性的；能迅速恢复的', 'able to recover quickly', 'adj', 3, 1, 'cet6', 5000, 4500, '');
        INSERT INTO zh_entries VALUES ('箱庭', '箱庭', 'xiang1 ting2', 'miniature garden/box garden');
        """
        XCTAssertEqual(sqlite3_exec(conn, ddl, nil, nil, nil), SQLITE_OK)
        sqlite3_close(conn)

        // 构造真实 GZIP 包测试流式解压安装
        let rawDB = try Data(contentsOf: srcDB)
        var rawBytes = [UInt8](rawDB)
        var compBuf = [UInt8](repeating: 0, count: rawBytes.count + 4096)
        let compLen = compression_encode_buffer(&compBuf, compBuf.count, &rawBytes, rawBytes.count, nil, COMPRESSION_ZLIB)
        XCTAssertGreaterThan(compLen, 0)
        var gz = Data([0x1F, 0x8B, 0x08, 0x00, 0, 0, 0, 0, 0, 0xFF])
        gz.append(contentsOf: compBuf.prefix(compLen))
        gz.append(Data(repeating: 0, count: 8))
        let gzURL = dir.appendingPathComponent("dicts.db.gz")
        try gz.write(to: gzURL)

        let targetDB = dir.appendingPathComponent("installed.db")
        let dict = BookOfflineDictionary(dbURL: targetDB)
        try dict.installFromGzipFile(gzURL)
        XCTAssertTrue(dict.isInstalled)

        let ja = try XCTUnwrap(dict.lookup(surface: "遠慮", lang: "ja"))
        XCTAssertEqual(ja.reading, "えんりょ")
        XCTAssertEqual(ja.jlpt, "N3")
        XCTAssertTrue(ja.l1.contains("客气"))

        let en = try XCTUnwrap(dict.lookup(surface: "resilient", lang: "en"))
        XCTAssertTrue(en.l1.contains("有弹性"))
        XCTAssertEqual(en.reading, "/rɪˈzɪljənt/")

        let zh = try XCTUnwrap(dict.lookup(surface: "箱庭", lang: "zh"))
        XCTAssertEqual(zh.reading, "xiang1 ting2")
    }

    func testProgressConflictReceiptCustomFontsWidgetSnapshotAndTTSCacheKey() throws {
        let conflictJSON = """
        {"ok": true, "position_conflict": true, "counted_seconds": 30,
         "state": {"cfi": "epubcfi(/6/20)", "fraction": 0.8, "chapter_title": "第八章"},
         "remote_state": {"cfi": "epubcfi(/6/20)", "fraction": 0.8, "chapter_title": "第八章"}}
        """
        let receipt = try LifeJSON.decode(BookProgressReceipt.self, from: Data(conflictJSON.utf8))
        XCTAssertTrue(receipt.positionConflict)
        XCTAssertEqual(receipt.remoteState?.chapterTitle, "第八章")
        XCTAssertEqual(ReaderEvent.parse(["type": "imageTap", "dataURL": "data:image/png;base64,AA=="]), .imageTap(dataURL: "data:image/png;base64,AA=="))

        // 自定义字体存储
        let fRoot = FileManager.default.temporaryDirectory.appendingPathComponent("fonts-\(UUID().uuidString)", isDirectory: true)
        let fStore = BookCustomFontStore(root: fRoot)
        let dummyFont = fRoot.appendingPathComponent("MyMincho.ttf")
        try FileManager.default.createDirectory(at: fRoot, withIntermediateDirectories: true)
        try Data(repeating: 0x41, count: 128).write(to: dummyFont)
        let imported = try fStore.importFont(from: dummyFont)
        XCTAssertEqual(imported.displayName, "MyMincho")
        XCTAssertEqual(fStore.list().count, 1)
        fStore.deleteFont(named: imported.fileName)
        XCTAssertTrue(fStore.list().isEmpty)

        // Widget 快照
        let suiteName = "org.hakoniwa.hibi.test.\(UUID().uuidString)"
        let defaults = try XCTUnwrap(UserDefaults(suiteName: suiteName))
        let bridge = ShuxiSharedBridge(containerURL: fRoot, defaults: defaults)
        let snap = SharedReadingWidgetSnapshot(bookId: 42, title: "金閣寺", authors: "三島由紀夫", chapterTitle: "三", fraction: 0.36, coverFileName: "c.jpg", updatedAt: Date())
        XCTAssertTrue(bridge.saveReadingSnapshot(snap, coverJPEG: Data([0xFF, 0xD8]), reloadWidgets: false))
        XCTAssertEqual(bridge.loadReadingSnapshot()?.bookId, 42)
        XCTAssertEqual(bridge.loadReadingSnapshot()?.percentText, "36%")
        defaults.removePersistentDomain(forName: suiteName)

        // Fish Audio 缓存键确定性
        let k1 = BookTTSPlayer.cacheKey(text: "こんにちは", model: "s3-pro-free", voiceId: "v1")
        let k2 = BookTTSPlayer.cacheKey(text: "こんにちは", model: "s3-pro-free", voiceId: "v2")
        XCTAssertEqual(k1.count, 64)
        XCTAssertNotEqual(k1, k2)

        // 回归：服务端返回 id 或 reference_id 都能解出真实 referenceId，不会与默认空 ID 撞车
        let voicesJSON = """
        {"ok": true, "models": ["s3-pro-free", "s2.1-pro-free"], "default_model": "s3-pro-free",
         "voices": [
           {"id": "", "name": "Fish 默认声线", "lang": "auto", "builtin": "1"},
           {"id": "0089dce5fefb4c6ba9b9f2f0debe1ddc", "name": "落ち着いた女性", "lang": "ja", "builtin": true},
           {"reference_id": "faccba1a8ac54016bcfc02761285e67f", "name": "温柔动听女声", "lang": "zh", "builtin": false}
         ]}
        """
        let env = try LifeJSON.decode(BookTTSVoicesEnvelope.self, from: Data(voicesJSON.utf8))
        XCTAssertEqual(env.voices.count, 3)
        XCTAssertEqual(env.voices[0].referenceId, "")
        XCTAssertTrue(env.voices[0].builtin)
        XCTAssertEqual(env.voices[1].referenceId, "0089dce5fefb4c6ba9b9f2f0debe1ddc")
        XCTAssertTrue(env.voices[1].builtin)
        XCTAssertEqual(env.voices[2].referenceId, "faccba1a8ac54016bcfc02761285e67f")
        XCTAssertFalse(env.voices[2].builtin)
        XCTAssertEqual(Set(env.voices.map(\.id)).count, 3)
        XCTAssertEqual(
            ShuxiModel.extractFishVoiceID("https://fish.audio/m/5161d41404314212af1254556477c17d/"),
            "5161d41404314212af1254556477c17d"
        )
    }

    func testTTSParagraphChunkingDualVoiceAndTimings() throws {
        let sents = [
            ReaderTTSSentence(id: 0, pIdx: 0, start: 0, end: 18, text: "幼時から父は金閣のことを語った。", visible: true),
            ReaderTTSSentence(id: 1, pIdx: 0, start: 18, end: 32, text: "京都の秋は静かだった。", visible: true),
            ReaderTTSSentence(id: 2, pIdx: 1, start: 0, end: 12, text: "「本当に行くのかい？", visible: true),
            ReaderTTSSentence(id: 3, pIdx: 1, start: 12, end: 22, text: "まだ暗いよ。」", visible: true),
            ReaderTTSSentence(id: 4, pIdx: 2, start: 0, end: 14, text: "私は静かに頷いた。", visible: true),
        ]

        // 角色分类：跨两句的未闭合日语引号同段内均判为对话
        let roles = BookTTSPlayer.classifySentenceRoles(sents)
        XCTAssertEqual(roles, [.narration, .narration, .dialogue, .dialogue, .narration])

        // 关双声线：整章短句合并成一个连续块，避免逐句情绪跳变
        let singleChunks = BookTTSPlayer.buildChunks(sentences: sents, startingAt: 0, dualVoice: false)
        XCTAssertEqual(singleChunks.count, 1)
        XCTAssertEqual(singleChunks[0].sentences.count, 5)
        XCTAssertTrue(singleChunks[0].joinedText.contains("\n"))

        // 开双声线：按旁白 / 对话 / 旁白自然切块，同角色相邻句依然合并连读
        let dualChunks = BookTTSPlayer.buildChunks(sentences: sents, startingAt: 0, dualVoice: true)
        XCTAssertEqual(dualChunks.count, 3)
        XCTAssertEqual(dualChunks[0].role, .narration)
        XCTAssertEqual(dualChunks[0].sentences.map(\.id), [0, 1])
        XCTAssertEqual(dualChunks[1].role, .dialogue)
        XCTAssertEqual(dualChunks[1].sentences.map(\.id), [2, 3])
        XCTAssertEqual(dualChunks[2].role, .narration)
        XCTAssertEqual(dualChunks[2].sentences.map(\.id), [4])

        // 声线解析：微软极稳引擎与 Fish 引擎切换互不串台
        XCTAssertEqual(
            BookTTSPlayer.resolveVoiceId(for: .narration, model: "edge-neural", primaryVoice: "ccdb58867c584a329a38a7bf44243b73", dualVoice: true, dialogueVoice: "", isJapanese: true),
            "ja-JP-NanamiNeural"
        )
        XCTAssertEqual(
            BookTTSPlayer.resolveVoiceId(for: .dialogue, model: "edge-neural", primaryVoice: "ja-JP-NanamiNeural", dualVoice: true, dialogueVoice: "", isJapanese: true),
            "ja-JP-KeitaNeural"
        )
        XCTAssertEqual(
            BookTTSPlayer.resolveVoiceId(for: .narration, model: "s3-pro-free", primaryVoice: "ja-JP-NanamiNeural", dualVoice: false, dialogueVoice: "", isJapanese: true),
            ""
        )

        // 时间轴映射与偏好往返
        let timings = [
            TTSSentenceTiming(startMs: 0, endMs: 1800),
            TTSSentenceTiming(startMs: 1800, endMs: 4200),
            TTSSentenceTiming(startMs: 4200, endMs: 6500),
        ]
        XCTAssertEqual(BookTTSPlayer.activeSentenceOffset(atMs: 500, timings: timings), 0)
        XCTAssertEqual(BookTTSPlayer.activeSentenceOffset(atMs: 2100, timings: timings), 1)
        XCTAssertEqual(BookTTSPlayer.activeSentenceOffset(atMs: 6500, timings: timings), 2)

        let prefsJSON = #"{"ttsModel":"edge-neural","ttsVoice":"ja-JP-NanamiNeural","ttsDualVoice":true,"ttsDialogueVoice":"ja-JP-KeitaNeural"}"#
        let prefs = try LifeJSON.decode(BookPrefs.self, from: Data(prefsJSON.utf8))
        XCTAssertEqual(prefs.ttsModel, "edge-neural")
        XCTAssertEqual(prefs.ttsVoice, "ja-JP-NanamiNeural")
        XCTAssertTrue(prefs.ttsDualVoice)
        XCTAssertEqual(prefs.ttsDialogueVoice, "ja-JP-KeitaNeural")

        // 首块控制在约 150 字加快首句出声，后续块扩至约 240 字保证整段语境
        let longSents = (0..<6).map { i in
            ReaderTTSSentence(id: i, pIdx: 0, start: i * 90, end: (i + 1) * 90, text: String(repeating: "文", count: 85) + "。", visible: true)
        }
        let tiered = BookTTSPlayer.buildChunks(sentences: longSents, startingAt: 0, dualVoice: false)
        XCTAssertEqual(tiered[0].sentences.count, 1) // 86 + 86 > 150 -> 首块快速起播
        XCTAssertEqual(tiered[1].sentences.count, 2) // 86 + 86 <= 240 -> 后续块整段合并

        // 兜底原因分类清晰可读
        XCTAssertEqual(BookTTSPlayer.classifyFallbackReason(LifeFailure.http(503, "Fish Audio 返回 402: insufficient credit")), "额度不足")
        XCTAssertEqual(BookTTSPlayer.classifyFallbackReason(LifeFailure.http(503, "Fish Audio 返回 429: rate limit")), "请求过频")
        XCTAssertEqual(BookTTSPlayer.classifyFallbackReason(NSError(domain: NSURLErrorDomain, code: NSURLErrorTimedOut)), "连接超时")
    }

    func testTTSMultiSpeakerCastRubySpokenTextAndCuratedPresets() throws {
        // 1. 57 款精选 Fish 声线全部唯一且走服务端永久缓存样音，不含过期签名
        let presets = BookTTSVoice.curatedFishPresets
        let nonDefault = presets.filter { !$0.referenceId.isEmpty }
        XCTAssertEqual(nonDefault.count, 57)
        XCTAssertEqual(Set(nonDefault.map(\.referenceId)).count, 57)
        for v in nonDefault {
            XCTAssertTrue(v.sampleAudio.hasPrefix("/api/books/tts/preview?model=fish-audio&voice="))
            XCTAssertFalse(v.sampleAudio.contains("X-Amz-Expires"))
        }

        // 2. 多角色分块：连续两段不同人物的对话绝不合并为同一块，且保留原书振假名 spokenText
        let sents = [
            ReaderTTSSentence(id: 0, pIdx: 0, start: 0, end: 8, text: "黒衣の客が座った。", spokenText: "くろごのきゃくがすわった。", isDialogue: false, visible: true),
            ReaderTTSSentence(id: 1, pIdx: 1, start: 0, end: 9, text: "「今夜も静かだね」", isDialogue: true, visible: true),
            ReaderTTSSentence(id: 2, pIdx: 2, start: 0, end: 8, text: "「ええ、そうね」", isDialogue: true, visible: true),
        ]
        let heuristicChunks = BookTTSPlayer.buildChunks(sentences: sents, startingAt: 0, dualVoice: true, multiVoice: true)
        XCTAssertEqual(heuristicChunks.count, 3)
        XCTAssertEqual(heuristicChunks[0].joinedText, "くろごのきゃくがすわった。")
        XCTAssertEqual(heuristicChunks[0].sentences[0].text, "黒衣の客が座った。")
        XCTAssertNotEqual(heuristicChunks[1].speakerName, heuristicChunks[2].speakerName)

        let explicitChunks = BookTTSPlayer.buildChunks(
            sentences: sents,
            startingAt: 0,
            dualVoice: true,
            multiVoice: true,
            sentenceSpeakers: [0: "旁白", 1: "マスター", 2: "ボッコちゃん"],
            speakerCast: ["マスター": "d738c70d206149e69f8e3b6fc8af9d96", "ボッコちゃん": "5a7a3dec0d9c415db57e9a7ce2ecee51"]
        )
        XCTAssertEqual(explicitChunks[1].speakerName, "マスター")
        XCTAssertEqual(explicitChunks[1].voiceOverride, "d738c70d206149e69f8e3b6fc8af9d96")
        XCTAssertEqual(explicitChunks[2].speakerName, "ボッコちゃん")
        XCTAssertEqual(explicitChunks[2].voiceOverride, "5a7a3dec0d9c415db57e9a7ce2ecee51")

        // 3. 多角色声线解析：优先使用角色配音表，未指定时按角色名哈希分流且不撞旁白
        let narrator = "0089dce5fefb4c6ba9b9f2f0debe1ddc"
        let vA = BookTTSPlayer.resolveVoiceId(
            for: .dialogue, model: "s3-pro-free", primaryVoice: narrator, dualVoice: true, dialogueVoice: "",
            isJapanese: true, speakerName: "角色 A", multiVoice: true
        )
        let vB = BookTTSPlayer.resolveVoiceId(
            for: .dialogue, model: "s3-pro-free", primaryVoice: narrator, dualVoice: true, dialogueVoice: "",
            isJapanese: true, speakerName: "角色 B", multiVoice: true
        )
        XCTAssertNotEqual(vA, narrator)
        XCTAssertNotEqual(vB, narrator)
        XCTAssertNotEqual(vA, vB)

        // 4. 细分语速档位与服务端剧本/默认方案模型解码
        XCTAssertTrue(BookTTSPlayer.rates.contains(0.9))
        XCTAssertTrue(BookTTSPlayer.rates.contains(1.1))
        XCTAssertTrue(BookTTSPlayer.rates.contains(1.15))

        let scriptJSON = #"{"ok":true,"book_id":7,"chapter_index":1,"engine":"fish-audio","mode":"llm","cache_hit":false,"speakers":[{"name":"ボッコちゃん","gender":"female","archetype":"female_calm","trait":"淡静","voice_id":"5a7a3dec0d9c415db57e9a7ce2ecee51","line_count":6}],"assignments":{"1":"ボッコちゃん"},"cast":{"ボッコちゃん":"5a7a3dec0d9c415db57e9a7ce2ecee51"}}"#
        let decoded = try LifeJSON.decode(BookTTSScriptEnvelope.self, from: Data(scriptJSON.utf8))
        XCTAssertEqual(decoded.speakers.first?.name, "ボッコちゃん")
        XCTAssertEqual(decoded.assignments["1"], "ボッコちゃん")
        XCTAssertEqual(decoded.cast["ボッコちゃん"], "5a7a3dec0d9c415db57e9a7ce2ecee51")
    }

    @MainActor
    func testTTSRound2EmotionTagsPronunciationsCacheKeyAndLiveActivityPriority() throws {
        // 1. 旁白和对白共用演技开关，关闭时都不注入
        let sents = [
            ReaderTTSSentence(id: 0, pIdx: 0, start: 0, end: 10, text: "部屋は静かだった。", isDialogue: false, visible: true),
            ReaderTTSSentence(id: 1, pIdx: 1, start: 0, end: 10, text: "「まだ若いのよ。」", isDialogue: true, visible: true),
        ]
        let withEmo = BookTTSPlayer.buildChunks(
            sentences: sents,
            startingAt: 0,
            dualVoice: true,
            multiVoice: true,
            sentenceSpeakers: [0: "旁白", 1: "ボッコちゃん"],
            emotionTags: true,
            sentenceEmotions: [0: "soft", 1: "whispering"]
        )
        XCTAssertEqual(withEmo[0].joinedText, "[soft] 部屋は静かだった。")
        XCTAssertEqual(withEmo[1].joinedText, "[whispering] 「まだ若いのよ。」")

        let withoutEmo = BookTTSPlayer.buildChunks(
            sentences: sents,
            startingAt: 0,
            dualVoice: true,
            multiVoice: true,
            sentenceSpeakers: [0: "旁白", 1: "ボッコちゃん"],
            emotionTags: false,
            sentenceEmotions: [0: "soft", 1: "whispering"]
        )
        let quiet = BookTTSPlayer.buildChunks(
            sentences: sents, startingAt: 0, dualVoice: true, multiVoice: true,
            sentenceSpeakers: [0: "旁白", 1: "ボッコちゃん"], emotionTags: true,
            sentenceEmotions: [0: "excited", 1: "whispering"], narrationLevel: 1, dialogueLevel: 2
        )
        XCTAssertEqual(quiet[0].joinedText, sents[0].spokenText)
        XCTAssertTrue(quiet[1].joinedText.hasPrefix("[whispering]"))
        XCTAssertEqual(withoutEmo[0].joinedText, "部屋は静かだった。")
        XCTAssertEqual(withoutEmo[1].joinedText, "「まだ若いのよ。」")

        // 2. 发音词典修订号驱动缓存键失效
        let ck0 = BookTTSPlayer.chunkCacheKey(text: "東雲", sentences: ["東雲"], model: "s3-pro-free", voiceId: "v1", pronRev: 0)
        let ck1 = BookTTSPlayer.chunkCacheKey(text: "東雲", sentences: ["東雲"], model: "s3-pro-free", voiceId: "v1", pronRev: 1)
        XCTAssertNotEqual(ck0, ck1)

        // 3. 模型解码：情绪 + partial + 发音词典 + BookPrefs.ttsEmotionTags
        let scriptJSON = #"{"ok":true,"book_id":3,"chapter_index":1,"partial":true,"emotions":{"1":"whispering"},"assignments":{"1":"ボッコちゃん"}}"#
        let sEnv = try LifeJSON.decode(BookTTSScriptEnvelope.self, from: Data(scriptJSON.utf8))
        XCTAssertTrue(sEnv.partial)
        XCTAssertEqual(sEnv.emotions["1"], "whispering")

        let pronJSON = #"{"ok":true,"rules":[{"id":"p1","source":"東雲","reading":"しののめ","scope":"book","book_id":3,"lang":"ja"}]}"#
        let pEnv = try LifeJSON.decode(BookTTSPronunciationsEnvelope.self, from: Data(pronJSON.utf8))
        XCTAssertEqual(pEnv.rules.first?.source, "東雲")
        XCTAssertEqual(pEnv.rules.first?.reading, "しののめ")
        XCTAssertEqual(pEnv.rules.first?.bookId, 3)

        let prefs = try LifeJSON.decode(BookPrefs.self, from: Data(#"{"ttsEmotionTags":false}"#.utf8))
        XCTAssertFalse(prefs.ttsEmotionTags)

        // 4. 后台跨章听书进度合并
        var pending = PendingBookProgress(bookId: 3, cfi: "epubcfi(/6/2!/4/8)", fraction: 0.2, chapterTitle: "一", chapterIndex: 0, pendingSeconds: 10, prefs: nil, updatedAt: Date())
        pending.merge(PendingBookProgress(bookId: 3, cfi: "", fraction: 0.45, chapterTitle: "二", chapterIndex: 1, pendingSeconds: 25, prefs: nil, updatedAt: Date().addingTimeInterval(30)))
        XCTAssertEqual(pending.cfi, "")
        XCTAssertEqual(pending.chapterIndex, 1)
        XCTAssertEqual(pending.chapterTitle, "二")
        XCTAssertEqual(pending.pendingSeconds, 35, accuracy: 0.01)

        // 5. 书箱独立听书灵动岛载荷：精准承载书名、章节、说话人与跳转深链
        let ttsSummary = BookTTSLiveIslandSummary(
            bookId: 3, bookTitle: "ボッコちゃん", subtitle: "ボッコちゃん · 一",
            speaker: "ボッコちゃん", linePreview: "「まだ若いのよ。」",
            isPlaying: true, progress: 0.4, deepLink: "shuxi://books/3"
        )
        let islandState = ShuxiListeningAttributes.ContentState(
            chapterTitle: ttsSummary.subtitle,
            speaker: ttsSummary.speaker,
            linePreview: ttsSummary.linePreview,
            isPlaying: ttsSummary.isPlaying,
            progress: ttsSummary.progress
        )
        XCTAssertEqual(ttsSummary.deepLink, "shuxi://books/3")
        XCTAssertEqual(islandState.speaker, "ボッコちゃん")
        XCTAssertTrue(islandState.isPlaying)
        XCTAssertEqual(islandState.progress, 0.4, accuracy: 0.001)
    }

    func testTTSPrefetchSlidingWindowAndNaturalPausePacing() {
        // 1. 块间停顿区分同段连读、跨段呼吸、旁白换对话与双人对戏
        let sNarP0a = ReaderTTSSentence(id: 0, pIdx: 0, start: 0, end: 10, text: "段落零前半。", isDialogue: false, visible: true)
        let sNarP0b = ReaderTTSSentence(id: 1, pIdx: 0, start: 10, end: 20, text: "段落零后半。", isDialogue: false, visible: true)
        let sNarP1 = ReaderTTSSentence(id: 2, pIdx: 1, start: 0, end: 10, text: "新段落旁白。", isDialogue: false, visible: true)
        let sDlgA = ReaderTTSSentence(id: 3, pIdx: 2, start: 0, end: 10, text: "「部活やってた？」", isDialogue: true, visible: true)
        let sDlgB = ReaderTTSSentence(id: 4, pIdx: 3, start: 0, end: 10, text: "「バスケだよ」", isDialogue: true, visible: true)

        let cNar0a = TTSPlaybackChunk(sentences: [sNarP0a], startSentenceIndex: 0, role: .narration, speakerName: "旁白", joinedText: sNarP0a.text)
        let cNar0b = TTSPlaybackChunk(sentences: [sNarP0b], startSentenceIndex: 1, role: .narration, speakerName: "旁白", joinedText: sNarP0b.text)
        let cNar1 = TTSPlaybackChunk(sentences: [sNarP1], startSentenceIndex: 2, role: .narration, speakerName: "旁白", joinedText: sNarP1.text)
        let cDlgA = TTSPlaybackChunk(sentences: [sDlgA], startSentenceIndex: 3, role: .dialogue, speakerName: "安達", joinedText: sDlgA.text)
        let cDlgB = TTSPlaybackChunk(sentences: [sDlgB], startSentenceIndex: 4, role: .dialogue, speakerName: "しまむら", joinedText: sDlgB.text)

        XCTAssertEqual(BookTTSPlayer.interChunkPauseMs(prev: cNar0a, next: cNar0b), 80)
        XCTAssertEqual(BookTTSPlayer.interChunkPauseMs(prev: cNar0b, next: cNar1), 260)
        XCTAssertEqual(BookTTSPlayer.interChunkPauseMs(prev: cNar1, next: cDlgA), 130)
        XCTAssertEqual(BookTTSPlayer.interChunkPauseMs(prev: cDlgA, next: cDlgB), 140)

        // 2. 滑窗预取：短对话超前预热 8 块，长旁白达到 48s 缓冲即止（至少 3 块）
        let shortChunks = (0..<12).map { i in
            TTSPlaybackChunk(
                sentences: [ReaderTTSSentence(id: i, pIdx: i, start: 0, end: 12, text: "「短い台詞です」", isDialogue: true, visible: true)],
                startSentenceIndex: i, role: .dialogue, speakerName: i % 2 == 0 ? "安達" : "しまむら", joinedText: "「短い台詞です」"
            )
        }
        XCTAssertEqual(BookTTSPlayer.prefetchWindowIndices(chunks: shortChunks, after: 0, rate: 1.0, isJapanese: true), [1, 2, 3, 4, 5, 6, 7, 8])

        let longText = String(repeating: "あ", count: 160)
        let longChunks = (0..<8).map { i in
            TTSPlaybackChunk(
                sentences: [ReaderTTSSentence(id: i, pIdx: i, start: 0, end: 160, text: longText, isDialogue: false, visible: true)],
                startSentenceIndex: i, role: .narration, speakerName: "旁白", joinedText: longText
            )
        }
        XCTAssertEqual(BookTTSPlayer.prefetchWindowIndices(chunks: longChunks, after: 0, rate: 1.0, isJapanese: true), [1, 2, 3])
    }

    func testTTSBugfixUsesIrodoriCrossSentenceDialogueAndCacheKeyDimensions() {
        let sents = [
            ReaderTTSSentence(id: 0, pIdx: 0, start: 0, end: 12, text: "あの頃、わたしの胸は揺れていた。", isDialogue: false, visible: true),
            ReaderTTSSentence(id: 1, pIdx: 1, start: 0, end: 10, text: "「ねえ、安達。", isDialogue: false, visible: true),
            ReaderTTSSentence(id: 2, pIdx: 1, start: 10, end: 28, text: "明日も放課後に二階の体育館へ一緒に行く？」", isDialogue: false, visible: true),
        ]
        // 1) 未闭合跨句引号对白不被斩断成旁白，且 model=s3-pro-free 配 irodori: 声线仍启用 irodori_lines
        let chunks = BookTTSPlayer.buildChunks(
            sentences: sents,
            startingAt: 0,
            model: "s3-pro-free",
            narratorVoice: "irodori:shimamura_hougetsu",
            dualVoice: true,
            multiVoice: true,
            sentenceSpeakers: [0: "しまむら", 1: "しまむら", 2: "しまむら"],
            speakerCast: ["しまむら": "irodori:shimamura_hougetsu"],
            emotionTags: true,
            sentenceIrodoriLines: [0: "<soft>あの頃、わたしの胸は揺れていた。</soft>", 1: "「ねえ、安達。", 2: "明日も放課後に二階の体育館へ一緒に行く？」"],
            sentenceStyles: [0: "穏やかな独白"],
            narrationLevel: 3, dialogueLevel: 3
        )
        XCTAssertEqual(chunks.count, 2)
        XCTAssertTrue(chunks[0].joinedText.contains("<soft>"))
        XCTAssertEqual(chunks[0].styleCaption, "穏やかな独白")
        XCTAssertEqual(chunks[1].role, .dialogue)
        XCTAssertEqual(chunks[1].sentences.count, 2)
        XCTAssertFalse(chunks[1].continuationText.isEmpty)

        // 2) chunkCacheKey 必须区分 bookId、styleCaption 与纠音内容摘要
        let kA = BookTTSPlayer.chunkCacheKey(text: "テスト", sentences: ["テスト"], model: "irodori-v5", voiceId: "irodori:aris", bookId: 6, pronDigest: "aa11", actingLevel: 3, styleCaption: "優しい")
        let kBookDiff = BookTTSPlayer.chunkCacheKey(text: "テスト", sentences: ["テスト"], model: "irodori-v5", voiceId: "irodori:aris", bookId: 27, pronDigest: "aa11", actingLevel: 3, styleCaption: "優しい")
        let kStyleDiff = BookTTSPlayer.chunkCacheKey(text: "テスト", sentences: ["テスト"], model: "irodori-v5", voiceId: "irodori:aris", bookId: 6, pronDigest: "aa11", actingLevel: 3, styleCaption: "激しい")
        let kPronDiff = BookTTSPlayer.chunkCacheKey(text: "テスト", sentences: ["テスト"], model: "irodori-v5", voiceId: "irodori:aris", bookId: 6, pronDigest: "bb22", actingLevel: 3, styleCaption: "優しい")
        XCTAssertNotEqual(kA, kBookDiff)
        XCTAssertNotEqual(kA, kStyleDiff)
        XCTAssertNotEqual(kA, kPronDiff)
    }

    func testPDFCBZModelsSeriesLabelsAndPrepareStatusDecode() throws {
        var pdfBook = LibraryBook(id: 1, title: "新映画理論集成 1", authors: "", fileExtension: "pdf", readable: true)
        var cbzBook = LibraryBook(id: 2, title: "化物語（上）", authors: "西尾維新", fileExtension: "cbz", readable: true)
        XCTAssertTrue(pdfBook.isPDFFile)
        XCTAssertTrue(pdfBook.openableInReader)
        XCTAssertFalse(pdfBook.isComicFile)
        XCTAssertTrue(cbzBook.isComicFile)
        XCTAssertTrue(cbzBook.openableInReader)

        var b1 = LibraryBook(id: 10, title: "安達としまむら", fileExtension: "epub", readable: true)
        b1.series = LibraryBook.Series(key: "adachi", title: "安達としまむら", volume: 1)
        var bDec = LibraryBook(id: 11, title: "安達としまむら 99.9", fileExtension: "epub", readable: true)
        bDec.series = LibraryBook.Series(key: "adachi", title: "安達としまむら", volume: 19990, label: "99.9")
        var bSS = LibraryBook(id: 12, title: "安達としまむら SS", fileExtension: "epub", readable: true)
        bSS.series = LibraryBook.Series(key: "adachi", title: "安達としまむら", volume: 1001, label: "SS")
        var bTop = LibraryBook(id: 13, title: "化物語（上）", fileExtension: "cbz", readable: true)
        bTop.series = LibraryBook.Series(key: "mono", title: "化物語", volume: 1, label: "上册")
        pdfBook.series = LibraryBook.Series(key: "film", title: "新映画理論集成", volume: 1)
        cbzBook.series = LibraryBook.Series(key: "film", title: "新映画理論集成", volume: 2)

        XCTAssertEqual(bDec.series?.displayLabel, "第 99.9 卷")
        XCTAssertEqual(bSS.series?.displayLabel, "SS")
        XCTAssertEqual(bTop.series?.displayLabel, "上册")
        let grouped = BookShelfGroups([bSS, bDec, b1])
        XCTAssertEqual(grouped.volumes["adachi"]?.map(\.id), [10, 11, 12])

        XCTAssertEqual(BookPDFHelper.pageFromCFI("pdf:12:选段"), 12)
        XCTAssertEqual(BookPDFHelper.pageFromCFI("cbz:3"), nil)
        XCTAssertEqual(BookPDFHelper.splitSentences("第一句。第二句！"), ["第一句。", "第二句！"])

        let sortedCBZ = CBZComicHelper.sortedImageEntries(from: ["__MACOSX/01.jpg", "10.webp", "README.txt", "2.png", "1.jpg"])
        XCTAssertEqual(sortedCBZ, ["1.jpg", "2.png", "10.webp"])
        XCTAssertEqual(CBZComicHelper.pairIndices(page: 0, count: 6, layout: .double, coverSingle: true), [0])
        XCTAssertEqual(CBZComicHelper.pairIndices(page: 0, count: 6, layout: .double, coverSingle: false), [0, 1])
        XCTAssertEqual(CBZComicHelper.pairIndices(page: 1, count: 6, layout: .double, coverSingle: true, isWideSpread: { $0 == 1 }), [1])
        for wide in 0..<6 {
            for page in 0..<6 {
                let visible = CBZComicHelper.pairIndices(page: page, count: 6, layout: .double,
                                                         coverSingle: true, isWideSpread: { $0 == wide })
                XCTAssertTrue(visible.contains(page))
                if page == wide { XCTAssertEqual(visible, [wide]) }
            }
        }

        let json = #"{"running":true,"status":"running","chapters_total":8,"chapters_directed":3,"weak_chapters":[5],"voices_bound_count":4,"irodori_online":true,"irodori_steps":20}"#
        let prep = try LifeJSON.decode(BookTTSPrepareStatus.self, from: Data(json.utf8))
        XCTAssertTrue(prep.running)
        XCTAssertEqual(prep.chaptersDirected, 3)
        XCTAssertEqual(prep.voicesBoundCount, 4)
        XCTAssertEqual(prep.weakChapters, [5])
        XCTAssertFalse(prep.isFullReady)
    }

    func testIrodoriEmotionShiftChunkingAndSupportingFallback() {
        let s0Text = "放課後の体育館二階はいつものように静かで、柔らかな風が窓から吹き込み、遠くの校庭から部活の掛け声がかすかに届く穏やかな午後だった。"
        let s0 = ReaderTTSSentence(
            id: 0, pIdx: 0, start: 0, end: s0Text.count,
            text: s0Text,
            isDialogue: false
        )
        let s1 = ReaderTTSSentence(
            id: 1, pIdx: 0, start: s0Text.count, end: s0Text.count + 34,
            text: "ところが次の瞬間、後ろから突然大きな声が響いて飛び上がりそうになった！",
            isDialogue: false
        )
        let chunks = BookTTSPlayer.buildChunks(
            sentences: [s0, s1],
            startingAt: 0,
            model: "irodori-v5",
            narratorVoice: "irodori:shimamura_hougetsu",
            dualVoice: true,
            multiVoice: true,
            sentenceSpeakers: [0: "しまむら", 1: "しまむら"],
            speakerCast: ["しまむら": "irodori:shimamura_hougetsu"],
            emotionTags: true,
            sentenceIrodoriLines: [
                0: "[calm, measured narration]\(s0Text)",
                1: "[flustered, sharp]ところが次の瞬間、後ろから突然大きな声が響いて飛び上がりそうになった！",
            ],
            sentenceStyles: [
                0: "落ち着いた自然な朗読調",
                1: "突然驚いて慌てる切迫した語り",
            ],
            narrationLevel: 3,
            dialogueLevel: 3
        )
        XCTAssertEqual(chunks.count, 2)
        XCTAssertEqual(chunks[1].styleCaption, "突然驚いて慌てる切迫した語り")
        XCTAssertFalse(chunks[1].continuationText.isEmpty)

        let fb = BookTTSPlayer.resolveVoiceId(
            for: .dialogue,
            model: "irodori-v5",
            primaryVoice: "irodori:shimamura_hougetsu",
            dualVoice: true,
            dialogueVoice: "",
            isJapanese: true,
            speakerName: "通行人",
            multiVoice: true
        )
        XCTAssertTrue(fb.hasPrefix("irodori:sup_"))
    }

    @MainActor
    func testWave2NextSeriesVolumeReadingEnvelopeAndScannedPDFDetection() throws {
        let dir = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
        defer { try? FileManager.default.removeItem(at: dir) }
        let life = ShuxiModel(snapshotCache: LocalSnapshotCache(directory: dir))
        var v1 = LibraryBook(id: 44, title: "物語シリーズ 01", fileExtension: "cbz", readable: true)
        v1.series = .init(key: "mono", title: "物語シリーズ", volume: 1)
        var v1_5 = LibraryBook(id: 45, title: "物語シリーズ 1.5", fileExtension: "cbz", readable: true)
        v1_5.series = .init(key: "mono", title: "物語シリーズ", volume: 10150, label: "1.5")
        var v2 = LibraryBook(id: 46, title: "物語シリーズ 02", fileExtension: "epub", readable: true)
        v2.series = .init(key: "mono", title: "物語シリーズ", volume: 2)
        life.books.library = [v2, v1_5, v1]
        XCTAssertEqual(life.nextSeriesVolume(after: v1)?.id, 45)
        XCTAssertEqual(life.nextSeriesVolume(after: v1_5)?.id, 46)
        XCTAssertNil(life.nextSeriesVolume(after: v2))

        let rawEnv = #"{"state":{"cfi":"cbz:3","fraction":0.5},"highlights":[],"bookmarks":[],"next_volume":{"id":46,"title":"物語シリーズ 02","extension":"epub","readable":true,"series":{"key":"mono","title":"物語シリーズ","volume":2}}}"#
        let env = try JSONDecoder().decode(BookReadingEnvelope.self, from: Data(rawEnv.utf8))
        XCTAssertEqual(env.nextVolume?.id, 46)
        XCTAssertEqual(env.nextVolume?.localExt, "epub")

        let blankData = UIGraphicsPDFRenderer(bounds: CGRect(x: 0, y: 0, width: 200, height: 280)).pdfData { ctx in
            ctx.beginPage()
            UIColor.white.setFill()
            ctx.fill(CGRect(x: 0, y: 0, width: 200, height: 280))
        }
        let scannedData = UIGraphicsPDFRenderer(bounds: CGRect(x: 0, y: 0, width: 200, height: 280)).pdfData { ctx in
            ctx.beginPage()
            UIColor.white.setFill()
            ctx.fill(CGRect(x: 0, y: 0, width: 200, height: 280))
            UIColor.black.setFill()
            ctx.fill(CGRect(x: 30, y: 40, width: 140, height: 180))
        }
        let blankDoc = try XCTUnwrap(PDFDocument(data: blankData))
        let scannedDoc = try XCTUnwrap(PDFDocument(data: scannedData))
        XCTAssertFalse(BookPDFHelper.isLikelyScannedPage(try XCTUnwrap(blankDoc.page(at: 0))))
        XCTAssertTrue(BookPDFHelper.isLikelyScannedPage(try XCTUnwrap(scannedDoc.page(at: 0))))
    }

    @MainActor
    func testFoliateReaderOpensEpubWithBareChapterAndStaleInnerCFI() async throws {
        let bookId = 880_001
        let epubData = Self.makeMinimalTwoChapterEpub(title: "回归样书", paragraphs: 120)
        let tmp = try writeTemp(epubData)
        defer {
            try? FileManager.default.removeItem(at: tmp)
            BookLocalStore.shared.deleteLocal(bookId: bookId, ext: "epub")
        }
        _ = try BookLocalStore.shared.install(tempFile: tmp, bookId: bookId, ext: "epub")

        let controller = FoliateReaderController()
        var ready = false
        controller.onEvent = { ev in
            if case .bridgeReady = ev { ready = true }
        }
        let host = ReaderPageHostController(controller: controller, background: .white)
        let window = UIWindow(frame: CGRect(x: 0, y: 0, width: 390, height: 810))
        window.rootViewController = host
        window.makeKeyAndVisible()
        defer {
            host.dismantle()
            window.isHidden = true
            window.rootViewController = nil
        }
        for _ in 0..<100 where !ready {
            try await Task.sleep(for: .milliseconds(50))
        }
        XCTAssertTrue(ready, "reader-bridge.html 应成功完成加载并发出 bridgeReady")

        let url = BookSchemeHandler.bookURL(bookId: bookId, ext: "epub")
        for candidate in ["epubcfi(/6/4!)", "epubcfi(/6/4)", "epubcfi(/6/4!/99/99:99)", "epubcfi(/6/800!)"] {
            let info = try await controller.open(
                url: url, cfi: candidate, chapterIndex: 1, fraction: 0.5,
                prefs: BookPrefs(), highlights: [], bookmarks: [], language: "ja", bookId: bookId
            )
            XCTAssertEqual(info["title"] as? String, "回归样书", "CFI \(candidate) 不应抛 JS 异常")
            let section = try await controller.call("return document.querySelector('foliate-view').lastLocation?.section?.current")
            XCTAssertEqual(section as? Int, 1, "失效的 \(candidate) 应回退到第二章")
        }
        let byChapter = try await controller.open(
            url: url, cfi: "", chapterIndex: 1, fraction: 0.5,
            prefs: BookPrefs(), highlights: [], bookmarks: [], language: "ja", bookId: bookId
        )
        XCTAssertEqual(byChapter["title"] as? String, "回归样书")
        let readPage = "const loc = document.querySelector('foliate-view').lastLocation; return [loc.cfi, loc.range.toString().slice(0, 40)]"
        let initial = try await controller.call(readPage) as? [String]
        for _ in 0..<3 {
            let moved = await controller.stepPage("next")
            XCTAssertTrue(moved)
        }
        let saved = try await controller.call(readPage) as? [String]
        let exact = try XCTUnwrap(saved?.first)
        XCTAssertNotEqual(saved?.last, initial?.last)
        _ = try await controller.open(url: url, cfi: exact, chapterIndex: 0, fraction: 0,
                                      prefs: BookPrefs(), highlights: [], bookmarks: [], bookId: bookId)
        let reopened = try await controller.call(readPage) as? [String]
        XCTAssertEqual(reopened?.last, saved?.last, "继续读必须恢复到同一段正文")
        _ = try await controller.open(url: url, cfi: "", chapterIndex: 0, fraction: 0.65,
                                      prefs: BookPrefs(), highlights: [], bookmarks: [], bookId: bookId)
        let fallback = try await controller.call("return document.querySelector('foliate-view').lastLocation?.fraction")
        XCTAssertGreaterThan(try XCTUnwrap(fallback as? Double), 0.4)

        let dir = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
        defer { try? FileManager.default.removeItem(at: dir) }
        let life = ShuxiModel(snapshotCache: LocalSnapshotCache(directory: dir))
        XCTAssertEqual(life.selectedTab, .shelf, "收束后的主入口默认停留在统一书架")
        let book = LibraryBook(id: bookId, title: "回归样书", fileExtension: "epub", readable: true)
        life.books.presentation = .listening
        life.openReaderFromNowPlaying(book)
        XCTAssertFalse(life.isNowPlayingPresented)
        XCTAssertEqual(life.books.activeReader?.id, bookId)
        guard case .reading(_, true) = life.books.presentation else {
            return XCTFail("台本的看原文应明确跟随朗读位置")
        }
        XCTAssertEqual(life.books.readerDisplayMode, .originalText)

        // 阅读器内已在场时，触发 nowplaying / listen 深链应原地切台本而非再叠全屏弹窗
        let sents = [ReaderTTSSentence(id: 0, pIdx: 0, start: 0, end: 6, text: "放課後。", isDialogue: false, visible: true)]
        life.books.activeReader = book
        life.books.ttsPlayer.installDebugPreviewState(
            book: book, chapterIndex: 1, chapterTitle: "第二章",
            sentences: sents, currentIndex: 0, speakers: [:], emotions: [:]
        )
        guard case .reading(_, false) = life.books.presentation else {
            return XCTFail("普通打开不应跟随台本")
        }
        let session = BookReaderSession(book: book)
        session.phase = .ready
        session.currentChapterIndex = 1
        life.books.ttsPlayer.attach(session: session, life: life)
        XCTAssertTrue(life.books.ttsPlayer.userTurnedAway, "暂停的台本不能抢走阅读位置")
        life.books.ttsPlayer.detachSession(session)
        life.handleDeepLink(URL(string: "shuxi://nowplaying")!)
        XCTAssertFalse(life.isNowPlayingPresented)
        XCTAssertEqual(life.books.readerDisplayMode, .dramaTranscript)
        XCTAssertFalse(life.books.ttsPlayer.canGoNextChapter || life.books.ttsPlayer.canGoPrevChapter ? false : true)
        XCTAssertTrue(life.books.ttsPlayer.canGoPrevChapter)
        XCTAssertTrue(BookTTSPlayer.isMeaningfulChapterBanner("制服ピンポン"))
        XCTAssertFalse(BookTTSPlayer.isMeaningfulChapterBanner("第 4 节"))
        XCTAssertEqual(
            BookTTSPlayer.resolveSkippedChapterTitle(
                returnedTitle: "一緒に授業をサボっている安達が「ピンポンしよう」",
                firstSentence: "一緒に授業をサボっている安達が「ピンポンしよう」と言い出した。",
                bannerTitle: "制服ピンポン",
                chapterIndex: 12
            ),
            "制服ピンポン"
        )
        life.books.ttsPlayer.syncChapterTitleFromReader("  制服ピンポン  ")
        XCTAssertEqual(life.books.ttsPlayer.activeChapterTitle, "制服ピンポン")
        life.books.ttsPlayer.stop()
        life.books.ttsPlayer.syncChapterTitleFromReader("不应生效")
        XCTAssertNotEqual(life.books.ttsPlayer.activeChapterTitle, "不应生效")
        life.books.activeReader = nil

        var st = try LifeJSON.decode(BookReadingState.self, from: Data(#"{"cfi":"epubcfi(/6/6)","current_chapter_index":3}"#.utf8))
        XCTAssertEqual(st.currentChapterIndex, 3)
        st.apply(PendingBookProgress(bookId: bookId, cfi: "", fraction: 0.6, chapterTitle: "第四章", chapterIndex: 4, pendingSeconds: 5, prefs: nil, updatedAt: Date()))
        XCTAssertEqual(st.currentChapterIndex, 4)
    }

    @MainActor
    func testContinueReadingKeepsExactPageThroughListeningAndRelaunch() async throws {
        let (store, dir) = tempStore()
        defer { try? FileManager.default.removeItem(at: dir) }
        let cache = LocalSnapshotCache(directory: dir)
        let model = ShuxiModel(books: BooksStore(local: store), snapshotCache: cache)
        model.client = nil
        var book = LibraryBook(id: 880_002, title: "回归样书", fileExtension: "epub", readable: true)
        book.reading.fraction = 0.36
        model.books.library = [book]
        XCTAssertEqual(model.localBookReading(book).state.fraction, 0.36)
        let page = "epubcfi(/6/26!/4/2,/38/1:2,/46/1:8)"
        var p = PendingBookProgress(bookId: book.id, cfi: page, fraction: 0.123, chapterTitle: "正文",
                                    chapterIndex: 12, pendingSeconds: 15, prefs: nil, updatedAt: Date())
        await model.reportBookProgress(p).value
        for coarse in ["", "epubcfi(/6/26!)", "epubcfi(/6/26)"] {
            p.cfi = coarse
            p.fraction = 0.46
            p.updatedAt = p.updatedAt.addingTimeInterval(1)
            await model.reportBookProgress(p).value
            XCTAssertEqual(model.books.library.first?.reading.cfi, page)
            XCTAssertEqual(store.pendingProgress()[book.id]?.cfi, page)
        }
        XCTAssertEqual(store.pendingProgress()[book.id]?.pendingSeconds, 60)
        store.removePending(bookId: book.id)
        book.reading.cfi = "epubcfi(/6/26)"
        book.reading.lastReadAt = "2040-01-01T00:00:00.001000+00:00"
        let restarted = ShuxiModel(books: BooksStore(local: store), snapshotCache: cache)
        restarted.client = nil
        restarted.books.library = [book]
        let restored = restarted.localBookReading(book).state
        XCTAssertEqual(restored.cfi, page)
        XCTAssertEqual(restored.fraction, 0.123)
        p.cfi = ""
        p.chapterIndex = 14
        p.chapterTitle = "下一章"
        await restarted.reportBookProgress(p).value
        XCTAssertEqual(restarted.localBookReading(book).state.currentChapterIndex, 14)
        XCTAssertEqual(restarted.books.library.first?.reading.cfi, "")
        XCTAssertGreaterThan(BookReadingState.readDate("2026-12-01T00:00:00.540000+00:00"),
                             BookReadingState.readDate("2026-12-01T00:00:00Z"))
    }

    func testEpubTOCExtractionAndPDFPageSentences() throws {
        let dir = FileManager.default.temporaryDirectory
        let epubURL = dir.appendingPathComponent("toc-check-\(UUID().uuidString).epub")
        let pdfURL = dir.appendingPathComponent("pdf-sentences-\(UUID().uuidString).pdf")
        defer {
            try? FileManager.default.removeItem(at: epubURL)
            try? FileManager.default.removeItem(at: pdfURL)
        }

        try Self.makeMinimalTwoChapterEpub(title: "目录测试").write(to: epubURL)
        let archive = try XCTUnwrap(BookEpubStreamArchive.open(fileURL: epubURL))
        let toc = archive.extractTOCEntries()
        XCTAssertEqual(toc.map(\.title), ["第一章", "第二章"])
        XCTAssertEqual(toc.map(\.chapterIndex), [0, 1])
        XCTAssertEqual(archive.chapterTitle(forSpineIndex: 0), "第一章")
        XCTAssertEqual(archive.chapterTitle(forSpineIndex: 1), "第二章")
        XCTAssertEqual(archive.chapterTitle(forSpineIndex: 5), "第二章")
        XCTAssertEqual(BookReadingState.epubSpineIndex(fromCFI: "epubcfi(/6/26!/4/2:0)"), 12)
        XCTAssertEqual(BookReadingState.epubSpineIndex(fromCFI: "epubcfi(/6/2!)"), 0)
        XCTAssertNil(BookReadingState.epubSpineIndex(fromCFI: "pdf:3"))

        let bounds = CGRect(x: 0, y: 0, width: 400, height: 600)
        let pdfData = UIGraphicsPDFRenderer(bounds: bounds).pdfData { ctx in
            let attrs: [NSAttributedString.Key: Any] = [.font: UIFont.systemFont(ofSize: 16)]
            ctx.beginPage()
            ("第一页第一句。第一页第二句！" as NSString).draw(
                in: CGRect(x: 24, y: 40, width: 350, height: 100),
                withAttributes: attrs
            )
            ctx.beginPage()
            ("第二页单句。" as NSString).draw(
                in: CGRect(x: 24, y: 40, width: 350, height: 100),
                withAttributes: attrs
            )
        }
        try pdfData.write(to: pdfURL)

        let p0 = try XCTUnwrap(BookPDFHelper.extractPageSentences(url: pdfURL, pageIndex: 0))
        XCTAssertEqual(p0.totalChapters, 2)
        XCTAssertEqual(p0.sentences.map(\.text), ["第一页第一句。", "第一页第二句！"])

        let p1 = try XCTUnwrap(BookPDFHelper.extractPageSentences(url: pdfURL, pageIndex: 1))
        XCTAssertEqual(p1.totalChapters, 2)
        XCTAssertEqual(p1.sentences.map(\.text), ["第二页单句。"])

        XCTAssertNil(BookPDFHelper.extractPageSentences(url: pdfURL, pageIndex: 99))
    }

    private static func makeMinimalTwoChapterEpub(title: String, paragraphs: Int = 1) -> Data {
        let body = (1...paragraphs).map { "<p>第\($0)段。放課後、体育館の二階は静かだった。</p>" }.joined()
        let entries: [(String, Data)] = [
            ("mimetype", Data("application/epub+zip".utf8)),
            ("META-INF/container.xml", Data(#"<?xml version="1.0" encoding="utf-8"?><container version="1.0" xmlns="urn:oasis:names:tc:opendocument:xmlns:container"><rootfiles><rootfile full-path="OEBPS/content.opf" media-type="application/oebps-package+xml"/></rootfiles></container>"#.utf8)),
            ("OEBPS/content.opf", Data("""
                <?xml version="1.0" encoding="utf-8"?>
                <package xmlns="http://www.idpf.org/2007/opf" version="3.0" unique-identifier="uid">
                  <metadata xmlns:dc="http://purl.org/dc/elements/1.1/"><dc:identifier id="uid">shuxi-test</dc:identifier><dc:title>\(title)</dc:title><dc:language>ja</dc:language></metadata>
                  <manifest>
                    <item id="nav" href="nav.xhtml" media-type="application/xhtml+xml" properties="nav"/>
                    <item id="ch1" href="ch1.xhtml" media-type="application/xhtml+xml"/>
                    <item id="ch2" href="ch2.xhtml" media-type="application/xhtml+xml"/>
                  </manifest>
                  <spine><itemref idref="ch1"/><itemref idref="ch2"/></spine>
                </package>
                """.utf8)),
            ("OEBPS/nav.xhtml", Data(#"<?xml version="1.0" encoding="utf-8"?><html xmlns="http://www.w3.org/1999/xhtml" xmlns:epub="http://www.idpf.org/2007/ops"><body><nav epub:type="toc"><ol><li><a href="ch1.xhtml">第一章</a></li><li><a href="ch2.xhtml">第二章</a></li></ol></nav></body></html>"#.utf8)),
            ("OEBPS/ch1.xhtml", Data(#"<?xml version="1.0" encoding="utf-8"?><html xmlns="http://www.w3.org/1999/xhtml"><body><h1>第一章</h1><p>放課後、体育館の二階は静かだった。</p></body></html>"#.utf8)),
            ("OEBPS/ch2.xhtml", Data(#"<?xml version="1.0" encoding="utf-8"?><html xmlns="http://www.w3.org/1999/xhtml"><body><h1>第二章</h1>\#(body)</body></html>"#.utf8)),
        ]
        return buildStoredZip(entries)
    }

    private static func buildStoredZip(_ entries: [(String, Data)]) -> Data {
        func u16(_ v: UInt16) -> Data { var x = v.littleEndian; return Data(bytes: &x, count: 2) }
        func u32(_ v: UInt32) -> Data { var x = v.littleEndian; return Data(bytes: &x, count: 4) }
        func crc32(_ data: Data) -> UInt32 {
            var crc: UInt32 = 0xFFFF_FFFF
            for b in data {
                crc ^= UInt32(b)
                for _ in 0..<8 { crc = (crc & 1) != 0 ? (crc >> 1) ^ 0xEDB8_8320 : (crc >> 1) }
            }
            return ~crc
        }
        var out = Data()
        var cd = Data()
        for (name, body) in entries {
            let nameData = Data(name.utf8)
            let crc = crc32(body)
            let offset = UInt32(out.count)
            out.append(u32(0x0403_4B50))
            out.append(u16(20)); out.append(u16(0)); out.append(u16(0))
            out.append(u16(0)); out.append(u16(0))
            out.append(u32(crc)); out.append(u32(UInt32(body.count))); out.append(u32(UInt32(body.count)))
            out.append(u16(UInt16(nameData.count))); out.append(u16(0))
            out.append(nameData); out.append(body)

            cd.append(u32(0x0201_4B50))
            cd.append(u16(20)); cd.append(u16(20)); cd.append(u16(0)); cd.append(u16(0))
            cd.append(u16(0)); cd.append(u16(0))
            cd.append(u32(crc)); cd.append(u32(UInt32(body.count))); cd.append(u32(UInt32(body.count)))
            cd.append(u16(UInt16(nameData.count))); cd.append(u16(0)); cd.append(u16(0))
            cd.append(u16(0)); cd.append(u16(0)); cd.append(u32(0)); cd.append(u32(offset))
            cd.append(nameData)
        }
        let cdOffset = UInt32(out.count)
        out.append(cd)
        out.append(u32(0x0605_4B50))
        out.append(u16(0)); out.append(u16(0))
        out.append(u16(UInt16(entries.count))); out.append(u16(UInt16(entries.count)))
        out.append(u32(UInt32(cd.count))); out.append(u32(cdOffset)); out.append(u16(0))
        return out
    }
}

private final class BooksProgressURLProtocol: URLProtocol {
    nonisolated(unsafe) static var paths: [String] = []
    nonisolated(unsafe) static var methods: [String] = []
    static func reset() { paths = []; methods = [] }

    override class func canInit(with request: URLRequest) -> Bool { true }
    override class func canonicalRequest(for request: URLRequest) -> URLRequest { request }
    override func startLoading() {
        Self.paths.append(request.url?.path ?? "")
        Self.methods.append(request.httpMethod ?? "")
        let resp = HTTPURLResponse(url: request.url!, statusCode: 200, httpVersion: "HTTP/1.1", headerFields: ["Content-Type": "application/json"])!
        client?.urlProtocol(self, didReceive: resp, cacheStoragePolicy: .notAllowed)
        let body = request.url?.path.hasPrefix("/api/books/manga/") == true
            ? #"{"items":[],"ok":true}"#
            : request.httpMethod == "PATCH"
            ? #"{"highlight":{"id":501,"cfi":"epubcfi(/6/8)","quote":"春","note":"重连后"}}"#
            : #"{"ok":true}"#
        client?.urlProtocol(self, didLoad: Data(body.utf8))
        client?.urlProtocolDidFinishLoading(self)
    }
    override func stopLoading() {}
}

private final class NativeMangaMockURLProtocol: URLProtocol {
    nonisolated(unsafe) static var paths: [String] = []
    nonisolated(unsafe) static var methods: [String] = []
    nonisolated(unsafe) static var page0Requests = 0
    static let samplePNG: Data = UIGraphicsImageRenderer(size: CGSize(width: 12, height: 12)).pngData { ctx in
        UIColor.white.setFill()
        ctx.fill(CGRect(x: 0, y: 0, width: 12, height: 12))
    }

    static func reset() {
        paths = []
        methods = []
        page0Requests = 0
    }

    override class func canInit(with request: URLRequest) -> Bool { true }
    override class func canonicalRequest(for request: URLRequest) -> URLRequest { request }

    override func startLoading() {
        let path = request.url?.path ?? ""
        Self.paths.append(path)
        Self.methods.append(request.httpMethod ?? "GET")

        let url = request.url!
        if path == "/api/books/manga/58/1/0" {
            Self.page0Requests += 1
            if Self.page0Requests == 1 {
                let errResp = HTTPURLResponse(url: url, statusCode: 502, httpVersion: "HTTP/1.1", headerFields: nil)!
                client?.urlProtocol(self, didReceive: errResp, cacheStoragePolicy: .notAllowed)
                client?.urlProtocol(self, didLoad: Data())
                client?.urlProtocolDidFinishLoading(self)
                return
            }
            let ok = HTTPURLResponse(url: url, statusCode: 200, httpVersion: "HTTP/1.1", headerFields: ["Content-Type": "image/png"])!
            client?.urlProtocol(self, didReceive: ok, cacheStoragePolicy: .notAllowed)
            client?.urlProtocol(self, didLoad: Self.samplePNG)
            client?.urlProtocolDidFinishLoading(self)
            return
        }
        if path == "/api/books/manga/58/1/1" {
            let ok = HTTPURLResponse(url: url, statusCode: 200, httpVersion: "HTTP/1.1", headerFields: ["Content-Type": "image/png"])!
            client?.urlProtocol(self, didReceive: ok, cacheStoragePolicy: .notAllowed)
            client?.urlProtocol(self, didLoad: Self.samplePNG)
            client?.urlProtocolDidFinishLoading(self)
            return
        }

        let json: String
        switch path {
        case "/api/books/manga/catalog/copy/1":
            json = #"{"items":[{"id":58,"title":"样书"}],"more":false}"#
        case "/api/books/manga/58/1":
            json = #"{"count":2}"#
        default:
            json = #"{"ok":true,"items":[]}"#
        }
        let resp = HTTPURLResponse(url: url, statusCode: 200, httpVersion: "HTTP/1.1", headerFields: ["Content-Type": "application/json"])!
        client?.urlProtocol(self, didReceive: resp, cacheStoragePolicy: .notAllowed)
        client?.urlProtocol(self, didLoad: Data(json.utf8))
        client?.urlProtocolDidFinishLoading(self)
    }

    override func stopLoading() {}
}

private final class SlowMangaReply: URLProtocol {
    static let started = DispatchSemaphore(value: 0)
    static let reply = DispatchSemaphore(value: 0)
    static var posts = 0
    static var query = ""
    override class func canInit(with request: URLRequest) -> Bool { true }
    override class func canonicalRequest(for request: URLRequest) -> URLRequest { request }
    override func stopLoading() {}
    override func startLoading() {
        let url = request.url!
        if request.httpMethod == "POST" {
            Self.posts += 1
            if Self.posts == 1 {
                Self.started.signal()
                _ = Self.reply.wait(timeout: .now() + 5)
            }
        } else {
            Self.query =
                URLComponents(url: url, resolvingAgainstBaseURL: false)?.queryItems?.first(where: { $0.name == "q" })?
                .value ?? ""
        }
        client?.urlProtocol(
            self,
            didReceive: HTTPURLResponse(
                url: url, statusCode: 200, httpVersion: nil, headerFields: ["Content-Type": "application/json"])!,
            cacheStoragePolicy: .notAllowed)
        client?.urlProtocol(self, didLoad: Data(#"{"ok":true,"items":[],"more":false}"#.utf8))
        client?.urlProtocolDidFinishLoading(self)
    }
}
final class MangaProgressTests: XCTestCase {
    @MainActor func testInFlightProgress() async throws {
        SlowMangaReply.posts = 0
        let base = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
        defer { try? FileManager.default.removeItem(at: base) }
        let store = MangaNativeStore(root: base)
        let conf = URLSessionConfiguration.ephemeral
        conf.protocolClasses = [SlowMangaReply.self]
        let client = try LifeClient(
            server: "https://review.invalid", key: "dummy", sessionToken: nil,
            session: URLSession(configuration: conf))
        let book = MangaTitle(id: 12, title: "Fixture", lang: "copy")
        let ch = MangaChapter(id: 3, title: "3", locked: false)
        store.saveProgress(book: book, chapter: ch, page: 2, count: 6, client: nil)
        let task = Task { await store.flushOutbox(client: client) }
        let started = await Task.detached { SlowMangaReply.started.wait(timeout: .now() + 4) == .success }.value
        XCTAssertTrue(started)
        store.saveProgress(book: book, chapter: ch, page: 3, count: 6, client: client)
        SlowMangaReply.reply.signal()
        await task.value
        await store.flushOutbox(client: client)
        let reopened = MangaNativeStore(root: base)
        XCTAssertEqual(reopened.shelfById[12]?.progress?.page, 3)
        await reopened.flushOutbox(client: client)
        XCTAssertEqual(SlowMangaReply.posts, 2)
    }
    @MainActor func testSearchKeepsReservedCharacters() async throws {
        let conf = URLSessionConfiguration.ephemeral
        conf.protocolClasses = [SlowMangaReply.self]
        let client = try LifeClient(
            server: "https://review.invalid", key: "dummy", sessionToken: nil,
            session: URLSession(configuration: conf))
        let base = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
        defer { try? FileManager.default.removeItem(at: base) }
        let store = MangaNativeStore(root: base)
        _ = try await store.fetchCatalog(client: client, lang: .copy, page: 1, query: "A&B + #1?")
        XCTAssertEqual(SlowMangaReply.query, "A&B + #1?")
    }

    @MainActor
    func testSavedChapterKeepsItsPageAcrossColdStarts() throws {
        let dir = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
        defer { try? FileManager.default.removeItem(at: dir) }
        let store = MangaNativeStore(root: dir)
        let book = MangaTitle(id: 901, title: "夏日列车", lang: "copy")
        let third = MangaChapter(id: 3, title: "第3话", locked: false)
        let fourth = MangaChapter(id: 4, title: "第4话", locked: false)
        store.togglePin(book: book, client: nil)
        store.saveProgress(book: book, chapter: third, page: 3, count: 6, client: nil)
        XCTAssertTrue(store.toggleBookmark(book: book, chapter: third, page: 3, count: 6, client: nil))
        let reopened = MangaNativeStore(root: dir)
        let item = try XCTUnwrap(reopened.shelfById[901])
        XCTAssertEqual(item.shelfRow?.reading.chapterTitle, "第3话 · 4 / 6 页")
        XCTAssertEqual(item.startPage(for: third), 3)
        XCTAssertTrue(item.pinned == true)
        XCTAssertEqual(item.marks?["3-3"]?.page, 3)
        reopened.saveProgress(book: item, chapter: fourth, page: 1, count: 9, client: nil)
        let latest = try XCTUnwrap(MangaNativeStore(root: dir).shelfById[901])
        XCTAssertEqual(latest.startPage(for: third), 3)
        XCTAssertEqual(latest.startPage(for: fourth), 1)
    }

    func testMissingAndLockedChaptersNeverResolveToFirstOrSameName() {
        let first = MangaChapter(id: 1, title: "第一话", locked: false)
        let locked = MangaChapter(id: 3, title: "第三话", locked: true)
        let other = MangaChapter(id: 4, title: "第三话", locked: false)
        let original = MangaTitle.Progress.Chapter(id: 3, title: "第三话")
        XCTAssertNil(original.resolve(in: [first]))
        XCTAssertNil(original.resolve(in: [first, locked, other]))
        let legacy = MangaTitle.Progress.Chapter(title: "第三话")
        XCTAssertEqual(legacy.resolve(in: [first, other]), other)
    }

    func testLocalNegativeIdEpubIsNotMisclassifiedAsOnlineManga() {
        let localEpub = LibraryBook(id: -77, title: "本地 EPUB", fileExtension: "epub")
        XCTAssertFalse(localEpub.isOnlineManga)
        XCTAssertFalse(localEpub.isComicFile)
        XCTAssertTrue(localEpub.openableInReader)

        let onlineManga = LibraryBook(id: -77, title: "在线漫画", fileExtension: "manga")
        XCTAssertTrue(onlineManga.isOnlineManga)
        XCTAssertTrue(onlineManga.isComicFile)
    }

    @MainActor
    func testHorizontalOverrideDisablesRTLAndScrubPreviewInterpolatesChapters() {
        let session = BookReaderSession(
            book: LibraryBook(id: 501, title: "竖排样本", fileExtension: "epub")
        )
        session.dir = "rtl"
        session.prefs.turnMode = .book
        session.prefs.writingMode = .auto
        XCTAssertTrue(session.isRTL)

        session.prefs.writingMode = .horizontal
        XCTAssertFalse(session.isRTL)

        session.toc = [
            ReaderTocEntry(id: 0, label: "序章", href: "c0.xhtml", depth: 0),
            ReaderTocEntry(id: 1, label: "第一章", href: "c1.xhtml", depth: 0),
            ReaderTocEntry(id: 2, label: "终章", href: "c2.xhtml", depth: 0),
        ]
        XCTAssertEqual(session.previewChapterTitle(for: 0.0), "序章")
        XCTAssertEqual(session.previewChapterTitle(for: 0.5), "第一章")
        XCTAssertEqual(session.previewChapterTitle(for: 1.0), "终章")
    }

    @MainActor
    func testIOSReadingDurationFormattingAndTTSBufferingPauseReset() {
        XCTAssertEqual(ReadingHeatmapData.formatDurationShort(0), "0分")
        XCTAssertEqual(ReadingHeatmapData.formatDurationShort(42 * 60), "42分")
        XCTAssertEqual(ReadingHeatmapData.formatDurationShort(5400), "1.5时")

        let player = BookTTSPlayer()
        player.isBuffering = true
        player.isPlaying = true
        player.pause()
        XCTAssertFalse(player.isBuffering)
        XCTAssertFalse(player.isPlaying)
    }

    @MainActor
    func testOnlineMangaDeepLinkRoutesToOnlineSourceNotCBZ() throws {
        let model = ShuxiModel()
        model.handleDeepLink(URL(string: "shuxi://manga/77")!)
        let active = try XCTUnwrap(model.books.activeReader)
        XCTAssertTrue(active.isOnlineManga)
        XCTAssertEqual(active.id, -77)
        let reader = BookComicReaderView(book: active)
        if case let .onlineManga(title, _, _, _) = reader.source {
            XCTAssertEqual(title.id, 77)
        } else {
            XCTFail("shuxi://manga/77 必须走 .onlineManga 而非 .cbz")
        }
    }

    @MainActor
    func testGlobalNoteJumpRoundTripAndLegacyHighlightColorNormalization() throws {
        let dir = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
        defer { try? FileManager.default.removeItem(at: dir) }
        let cache = LocalSnapshotCache(directory: dir)
        let model = ShuxiModel(snapshotCache: cache)
        let book = LibraryBook(id: 88, title: "色板测试", fileExtension: "pdf")
        model.books.library = [book]

        XCTAssertEqual(BookHighlight.normalizedColor("blue"), "sky")
        XCTAssertEqual(BookHighlight.normalizedColor("green"), "mint")
        XCTAssertEqual(BookHighlight.normalizedColor("pink"), "rose")
        XCTAssertEqual(BookHighlight.normalizedColor("violet"), "violet")
        XCTAssertEqual(BookHighlight.normalizedColor("unknown"), "amber")

        let legacy = BookHighlight(id: 1, cfi: "pdf:12:原文摘录", quote: "原文摘录", note: "批注", chapterTitle: "第 12 页", color: "blue")
        let env = BookReadingEnvelope(book: book, state: BookReadingState(), highlights: [legacy])
        if let raw = try? JSONEncoder().encode(env) {
            cache.save(raw, for: ShuxiModel.bookReadingCacheKey(88))
        }
        let filtered = model.cachedGlobalNotes(color: "sky")
        XCTAssertEqual(filtered.count, 1)
        XCTAssertEqual(filtered.first?.cfi, "pdf:12:原文摘录")

        model.openBook(id: 88, jumpToCFI: "pdf:12:原文摘录")
        XCTAssertEqual(model.consumePendingJump(for: 88), "pdf:12:原文摘录")
        XCTAssertNil(model.consumePendingJump(for: 88))
    }

    func testLocalTXTConversionAndTotalSizeIncludesIOSCaches() throws {
        let root = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString, isDirectory: true)
        let docsBooks = root.appendingPathComponent("Documents/HakoniwaBooks", isDirectory: true)
        let cachesCovers = root.appendingPathComponent("Caches/BookCovers", isDirectory: true)
        let cachesTTS = root.appendingPathComponent("Caches/BookTTSAudio", isDirectory: true)
        try FileManager.default.createDirectory(at: docsBooks, withIntermediateDirectories: true)
        try FileManager.default.createDirectory(at: cachesCovers, withIntermediateDirectories: true)
        try FileManager.default.createDirectory(at: cachesTTS, withIntermediateDirectories: true)
        defer { try? FileManager.default.removeItem(at: root) }

        let store = BookLocalStore(root: docsBooks, coversDir: cachesCovers, pendingURL: root.appendingPathComponent("pending.json"))
        let txtBytes = Data("第一章 启程\n这是本地纯文本导入测试。\n".utf8)
        let tmpTxt = root.appendingPathComponent("sample.txt")
        try txtBytes.write(to: tmpTxt)
        _ = try store.install(tempFile: tmpTxt, bookId: -501, ext: "txt")
        let epubURL = try store.ensureVirtualEPUBForLocalTXT(bookId: -501, title: "文本样书")
        XCTAssertTrue(FileManager.default.fileExists(atPath: epubURL.path))
        XCTAssertNotNil(BookEpubStreamArchive.open(fileURL: epubURL))

        try Data(repeating: 9, count: 400).write(to: cachesCovers.appendingPathComponent("1.img"))
        try Data(repeating: 8, count: 600).write(to: cachesTTS.appendingPathComponent("x.audio"))
        XCTAssertGreaterThanOrEqual(store.totalSize(), 1000)
    }

    @MainActor
    func testUnauthorized401SetsAuthExpired() {
        let model = ShuxiModel()
        XCTAssertFalse(model.authExpired)
        model.handleAuthErrorIfNeeded(LifeFailure.http(401, "unauthorized"))
        XCTAssertTrue(model.authExpired)
        model.configure(server: ShuxiModel.defaultServer, key: "fresh")
        XCTAssertFalse(model.authExpired)
    }
}
