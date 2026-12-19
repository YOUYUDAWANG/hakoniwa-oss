import Foundation

enum ReaderDisplayMode: String, Hashable {
    case originalText
    case dramaTranscript
}

/// 阅读与听书状态仓（书箱独立 App 核心状态，兼容完整离线书架、进度同步与多角色听书）。
@Observable
@MainActor
final class BooksStore {
    var library: [LibraryBook] = []
    var mangaShelf: [MangaTitle] = []
    var mangaError: String?
    var loading = false
    var importing = false
    var error: String?
    /// 正在下载到本机的书：bookId → 0…1
    var downloadProgress: [Int: Double] = [:]
    /// 本机文件增删后 +1，让「已存本机」标记重新计算
    var localTick = 0
    /// 全屏阅读器当前打开的书与展示模式（原文 ⇄ 台本）
    // 纯听书不加载阅读器。第一次切到原文时，在同一个全屏窗口里挂载书页。
    enum Presentation {
        case listening
        case reading(LibraryBook, followPlayback: Bool)
    }
    var presentation: Presentation?
    var activeReader: LibraryBook? {
        get {
            if case let .reading(book, _) = presentation { return book }
            return nil
        }
        set { presentation = newValue.map { .reading($0, followPlayback: false) } }
    }
    var readerDisplayMode: ReaderDisplayMode = .originalText
    var visibleChatBookID: Int?
    /// 深链 `shuxi://books/{id}` 或 `shuxi://listen/{id}` 先到、书库还没拉到时先记着
    var pendingOpenBookID: Int?
    var pendingListenBookID: Int?
    /// 从全局笔记点击跳回原书时指定要直达的原文锚点（EPUB CFI 或 `pdf:{page}`）。
    var pendingJump: (bookId: Int, cfi: String)?

    var searchResults: [BookSearchItem] = []
    var searching = false
    var searchError: String?
    @ObservationIgnored var searchTask: Task<Void, Never>?
    @ObservationIgnored var searchTerm = ""

    func clearSearch() {
        searchTask?.cancel()
        searchTask = nil
        searchTerm = ""
        searching = false
        searchError = nil
        searchResults.removeAll()
    }
    var fetchingRefs: Set<String> = []

    /// 跨端进度冲突：另一端在更晚时间推进了位置，等待用户选择跳转或保留本机位置
    var pendingConflict: (bookId: Int, remote: BookReadingState)?
    /// 待联网同步的离线写入条数
    var outboxCount: Int = BookOutboxStore.shared.count
    /// 听书可用模型、音色列表、语种默认方案与全局后台听书播放器
    var ttsModels: [String] = ["s3-pro-free", "s2.1-pro-free", "edge-neural"]
    var ttsVoices: [BookTTSVoice] = BookTTSVoice.builtinPresets
    var edgeTTSVoices: [BookTTSVoice] = BookTTSVoice.edgePresets
    var ttsDefaults: BookTTSDefaults = BookTTSDefaults()
    var ttsPronunciations: [BookTTSPronunciationRule] = []
    var ttsPronunciationRevision: Int = 0
    let ttsPlayer = BookTTSPlayer()

    @ObservationIgnored var local: BookLocalStore
    @ObservationIgnored var outbox: BookOutboxStore
    @ObservationIgnored var fonts: BookCustomFontStore
    @ObservationIgnored var dictionary: BookOfflineDictionary
    var mangaStore: MangaNativeStore
    @ObservationIgnored private let covers = NSCache<NSNumber, ShuxiImage>()
    @ObservationIgnored var flushing = false
    @ObservationIgnored var flushingOutbox = false
    /// 每本书各有一个补传任务：换书或反复关书时不会互相抢同一把 flushing 锁而漏报。
    @ObservationIgnored var progressFlushTasks: [Int: Task<Void, Never>] = [:]
    // 已打开的编辑框仍可能拿着同步前的临时编号。
    @ObservationIgnored var syncedHighlights: [Int: Int] = [:]
    @ObservationIgnored var syncedBookmarks: [Int: Int] = [:]
    /// 每本书最后一次由服务端确认过的 CFI，供离线或短间隔翻页携带 base_cfi 判冲突。
    @ObservationIgnored var confirmedBookCFI: [Int: String] = [:]
    @ObservationIgnored private var localTempCounter = 0

    init(
        local: BookLocalStore = .shared,
        outbox: BookOutboxStore = .shared,
        mangaStore: MangaNativeStore = .shared,
        fonts: BookCustomFontStore = .shared,
        dictionary: BookOfflineDictionary = .shared
    ) {
        self.local = local
        self.outbox = outbox
        self.mangaStore = mangaStore
        self.fonts = fonts
        self.dictionary = dictionary
        self.outboxCount = outbox.count
    }


    /// 换账号时原地切到另一套本机存储；调用方负责随后重新拉书架，绝不把旧账号内存投影过去。
    func resetForAccount(
        local: BookLocalStore,
        outbox: BookOutboxStore,
        mangaStore: MangaNativeStore? = nil,
        fonts: BookCustomFontStore? = nil,
        dictionary: BookOfflineDictionary? = nil
    ) {
        ttsPlayer.stop()
        activeReader = nil
        presentation = nil
        library = []
        mangaShelf = []
        mangaError = nil
        error = nil
        downloadProgress = [:]
        covers.removeAllObjects()
        pendingConflict = nil
        pendingJump = nil
        syncedHighlights = [:]
        syncedBookmarks = [:]
        confirmedBookCFI = [:]
        self.local = local
        self.outbox = outbox
        if let mangaStore { self.mangaStore = mangaStore }
        if let fonts { self.fonts = fonts }
        if let dictionary { self.dictionary = dictionary }
        #if os(macOS)
        ttsPlayer.configureDiskCache(directory: local.ttsCacheDir)
        #endif
        outboxCount = outbox.count
        localTick &+= 1
    }

    func nextLocalTempID() -> Int {
        localTempCounter += 1
        return -Int(Date().timeIntervalSince1970 * 100) - localTempCounter
    }

    func isLocal(_ book: LibraryBook) -> Bool {
        _ = localTick
        if local.isDownloaded(bookId: book.id, ext: book.readerExt) { return true }
        if book.localExt == "txt", local.isDownloaded(bookId: book.id, ext: "txt") { return true }
        return false
    }

    /// 「继续阅读」：最近读过、还没读完的那本。
    var continueBook: LibraryBook? {
        library
            .filter { $0.reading.lastReadAt != nil && $0.reading.fraction < 0.995 && $0.openableInReader }
            .max { ($0.reading.lastReadAt ?? "") < ($1.reading.lastReadAt ?? "") }
    }

    func clearCover(_ id: Int) { covers.removeObject(forKey: NSNumber(value: id)) }

    func cachedCover(_ id: Int) -> ShuxiImage? { covers.object(forKey: NSNumber(value: id)) }
    func storeCover(_ image: ShuxiImage, id: Int) { covers.setObject(image, forKey: NSNumber(value: id)) }

    /// 本机进度比服务端摘要新时，书架上显示本机的。
    func applyPending(_ pending: [Int: PendingBookProgress]) {
        guard !pending.isEmpty else { return }
        for i in library.indices {
            guard let p = pending[library[i].id] else { continue }
            library[i].reading.applyPosition(p)
        }
    }
}

enum BooksFailure: LocalizedError {
    case offlineNotDownloaded
    case unsupported(String)

    var errorDescription: String? {
        switch self {
        case .offlineNotDownloaded:
            #if os(macOS)
            return "这本书还没存到本机，联网后打开一次就会永久留在这台 Mac 上。"
            #else
            return "这本书还没存到本机，联网后打开一次就会永久留在手机上。"
            #endif
        case let .unsupported(ext): return "\(ext.uppercased()) 格式暂时只能下载原文件，阅读器打不开。"
        }
    }
}

@MainActor
extension ShuxiModel {
    static let booksLibraryCacheKey = "books_library"
    static func bookReadingCacheKey(_ id: Int) -> String { "book_reading_\(id)" }

    /// 阅读偏好按设备端拆分；Mac 与 iPhone 的字号/版心互不覆盖。
    static var readingClientID: String {
        #if os(macOS)
        "mac"
        #else
        "ios"
        #endif
    }

    // MARK: - 书库

    func loadBooks(force: Bool = false) async {
        // 网络监听要独立于书架加载：断网时写下的东西，靠它才能在联网那一刻自己补传，
        // 而不是等用户下次手动刷新书架。
        BookNetworkMonitor.shared.start { [weak self] in
            Task { await self?.flushAllOfflineBookData() }
        }
        if books.library.isEmpty, let cached = snapshotCache.load(BookLibraryEnvelope.self, for: Self.booksLibraryCacheKey) {
            books.library = cached.books
            books.applyPending(books.local.pendingProgress())
        }
        guard let client else {
            if books.library.isEmpty { books.error = LifeFailure.notConfigured.localizedDescription }
            return
        }
        if books.loading && !force { return }
        books.loading = true
        defer { books.loading = false }
        let epoch = authEpoch
        await flushAllOfflineBookData()
        do {
            let pair = try await client.getWithRaw("api/books/library?limit=200&sort=recent", as: BookLibraryEnvelope.self, owner: true)
            guard epoch == authEpoch else { return }
            books.library = books.library.filter { $0.id < 0 } + pair.value.books
            books.applyPending(books.local.pendingProgress())
            var next = pair.value.nextOffset
            var seen = Set(books.library.map(\.id))
            while let offset = next {
                let page = try await client.get("api/books/library?limit=200&sort=recent&offset=\(offset)", as: BookLibraryEnvelope.self, owner: true)
                guard epoch == authEpoch else { return }
                books.library.append(contentsOf: page.books.filter { seen.insert($0.id).inserted })
                next = page.nextOffset
            }
            let pendingNow = books.local.pendingProgress()
            for item in books.library where item.id > 0 && pendingNow[item.id] == nil && !item.reading.cfi.isEmpty {
                books.confirmedBookCFI[item.id] = item.reading.cfi
            }
            books.applyPending(pendingNow)
            saveBookLibrarySnapshot()
            authExpired = false
            books.error = nil
            BookSpotlightIndexer.index(books: books.library, localStore: books.local)
            BookWidgetSync.sync(book: books.continueBook, localStore: books.local)
        } catch {
            guard epoch == authEpoch else { return }
            handleAuthErrorIfNeeded(error)
            // 没网时书架照样从快照出，只在什么都没有时才报错；401 由 authExpired 横幅明确提示
            books.error = (books.library.isEmpty && !authExpired) ? error.localizedDescription : nil
        }
        if let pending = books.pendingOpenBookID {
            books.pendingOpenBookID = nil
            openBook(id: pending)
        }
        if let listenId = books.pendingListenBookID {
            books.pendingListenBookID = nil
            if let book = books.library.first(where: { $0.id == listenId }) {
                #if os(iOS)
                await startHeadlessListening(book: book)
                #else
                books.activeReader = book
                #endif
            } else {
                openBook(id: listenId)
            }
        }
    }

    /// 深链与快捷方式：`shuxi://books/{id}` 直接全屏打开。书库还没拉到时，本机有这本的文件也能开。
    func openBook(id: Int, jumpToCFI cfi: String? = nil) {
        if let cfi, !cfi.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty {
            books.pendingJump = (bookId: id, cfi: cfi)
        }
        books.readerDisplayMode = .originalText
        if let book = books.library.first(where: { $0.id == id }) {
            books.activeReader = book
            return
        }
        if let ext = localExtOnDisk(bookId: id) {
            books.activeReader = LibraryBook(id: id, title: "", fileExtension: ext)
            return
        }
        books.pendingOpenBookID = id
        Task { await loadBooks() }
    }

    func consumePendingJump(for bookId: Int) -> String? {
        guard let jump = books.pendingJump, jump.bookId == bookId else { return nil }
        books.pendingJump = nil
        return jump.cfi
    }

    /// 查找同系列的下一本可直读分卷（兼容本地跨格式排列与后端 next_volume 提示）。
    func nextSeriesVolume(after book: LibraryBook, remoteHint: LibraryBook? = nil) -> LibraryBook? {
        guard let curSeries = book.series else {
            if let hint = remoteHint, hint.openableInReader, hint.id != book.id { return hint }
            return nil
        }
        let matches = books.library
            .filter { $0.openableInReader && $0.series?.key == curSeries.key }
            .sorted {
                let a = $0.series?.sortKey ?? 0
                let b = $1.series?.sortKey ?? 0
                return a != b ? a < b : $0.id < $1.id
            }
        for candidate in matches where candidate.id != book.id {
            if (candidate.series?.sortKey ?? 0) > curSeries.sortKey {
                return candidate
            }
        }
        if let hint = remoteHint, hint.openableInReader, hint.id != book.id {
            return hint
        }
        return nil
    }

    /// 阅读器卷末无缝切换到下一卷。
    func openNextVolume(_ next: LibraryBook) {
        HibiHaptics.selection()
        books.readerDisplayMode = .originalText
        books.visibleChatBookID = nil
        books.activeReader = next
    }

    private func localExtOnDisk(bookId: Int) -> String? {
        let names = (try? FileManager.default.contentsOfDirectory(atPath: books.local.root.path)) ?? []
        return names.first { $0.hasPrefix("\(bookId).") && !$0.hasSuffix(".part") }
            .map { ($0 as NSString).pathExtension }
    }

    // MARK: - 本机文件

    /// 已存本机就直接用；没有就下载（第一次打开即永久留存）。
    func ensureBookLocal(_ book: LibraryBook) async throws -> URL {
        let store = books.local
        if store.isDownloaded(bookId: book.id, ext: book.readerExt) {
            return store.localURL(for: book.id, ext: book.readerExt)
        }
        // 本机导入或离线缓存的 .txt：直接在本机无损打包为虚拟 EPUB，绝不向服务端请求负 ID 导致 404。
        if book.localExt == "txt", store.isDownloaded(bookId: book.id, ext: "txt") {
            let bookId = book.id
            let title = book.displayTitle
            let authors = book.authors
            let lang = book.language
            let epubURL = try await Task.detached(priority: .userInitiated) {
                try store.ensureVirtualEPUBForLocalTXT(bookId: bookId, title: title, authors: authors, language: lang)
            }.value
            books.localTick &+= 1
            return epubURL
        }
        guard book.id > 0 else {
            throw BookLocalError.localFileMissing
        }
        guard let client else { throw BooksFailure.offlineNotDownloaded }
        books.downloadProgress[book.id] = 0
        defer {
            books.downloadProgress[book.id] = nil
            books.localTick &+= 1
        }
        do {
            let url = try await store.download(book: book, client: client) { [weak self] value in
                guard let self, self.books.downloadProgress[book.id] != nil else { return }
                self.books.downloadProgress[book.id] = value
            }
            Task { [weak self] in
                await self?.fetchBookEnhancementBundle(bookId: book.id)
            }
            return url
        } catch let err as URLError where [.notConnectedToInternet, .networkConnectionLost, .timedOut, .cannotFindHost, .cannotConnectToHost].contains(err.code) {
            throw BooksFailure.offlineNotDownloaded
        } catch {
            handleAuthErrorIfNeeded(error)
            throw error
        }
    }

    // MARK: - 认知增强与离线预取

    func fetchBookEnhancementBundle(
        bookId: Int,
        furiganaMode: String = "smart",
        aidMode: String = "adaptive"
    ) async {
        guard let client, bookId > 0 else { return }
        let path = "api/books/\(bookId)/enhancements/bundle?furigana=\(furiganaMode)&aid=\(aidMode)"
        if let bundle = try? await client.get(path, as: BookEnhancementBundle.self, owner: true), bundle.ok {
            books.local.saveEnhancementBundle(bundle, aidMode: aidMode, furiganaMode: furiganaMode)
        }
    }

    func fetchBookChapterEnhancement(
        bookId: Int,
        chapter: Int,
        furiganaMode: String = "smart",
        aidMode: String = "adaptive",
        spoilerMode: String = "protect"
    ) async -> BookChapterEnhancement? {
        guard let client else { return nil }
        let path = "api/books/\(bookId)/enhancement?chapter=\(chapter)&furigana=\(furiganaMode)&aid=\(aidMode)"
        if let fresh = try? await client.get(path, as: BookChapterEnhancement.self, owner: true), fresh.ok {
            let resolvedMode = fresh.spoilerBoundary.spoilerMode.isEmpty ? spoilerMode : fresh.spoilerBoundary.spoilerMode
            books.local.saveEnhancement(
                fresh, bookId: bookId,
                aidMode: aidMode, furiganaMode: furiganaMode, spoilerMode: resolvedMode
            )
            return fresh
        }
        return nil
    }

    func lookupBookWord(
        bookId: Int,
        chapter: Int,
        surface: String,
        lang: String = "ja",
        pIdx: Int? = nil,
        sentence: String = "",
        paragraph: String = ""
    ) async -> BookLookupEntry? {
        guard let client else { return nil }
        var body: [String: Any] = [
            "surface": surface,
            "lang": lang,
            "chapter_index": chapter,
            "sentence": sentence,
            "paragraph": paragraph,
        ]
        if let pIdx { body["p_idx"] = pIdx }
        let out = try? await client.post(
            "api/books/\(bookId)/lookup",
            json: body,
            as: BookExplainEnvelope.self,
            owner: true
        )
        return out?.entry
    }

    func explainBookPassage(
        bookId: Int,
        chapter: Int,
        quote: String,
        depth: Int,
        pIdx: Int? = nil,
        sentence: String = "",
        paragraph: String = ""
    ) async -> BookLookupEntry? {
        guard let client else { return nil }
        var body: [String: Any] = [
            "chapter_index": chapter,
            "quote": quote,
            "depth": depth,
            "sentence": sentence,
            "paragraph": paragraph,
        ]
        if let pIdx { body["p_idx"] = pIdx }
        let out = try? await client.post(
            "api/books/\(bookId)/explain",
            json: body,
            as: BookExplainEnvelope.self,
            owner: true
        )
        return out?.entry
    }

    func fetchBookCognitiveProfile(lang: String = "ja") async -> BookProfileSummary? {
        guard let client else { return nil }
        let enc = lang.addingPercentEncoding(withAllowedCharacters: .urlQueryAllowed) ?? "ja"
        return try? await client.get(
            "api/books/cognition/profile?detail=1&calibration=1&lang=\(enc)",
            as: BookProfileSummary.self,
            owner: true
        )
    }

    func sendBookCognitionFeedback(
        kind: String,
        lang: String,
        targetKind: String,
        targetKey: String,
        bookId: Int,
        chapter: Int,
        quote: String,
        detail: String = "",
        epistemicRole: String = "user_view",
        chapterTitle: String = "",
        reading: String = "",
        correctionKind: String = ""
    ) async -> Bool {
        var strPayload: [String: String] = [
            "kind": kind,
            "lang": lang,
            "target_kind": targetKind,
            "target_key": targetKey,
            "quote": quote,
            "detail": detail,
        ]
        if !reading.isEmpty { strPayload["reading"] = reading }
        if !correctionKind.isEmpty { strPayload["correction_kind"] = correctionKind }
        if kind == "save_thought" {
            strPayload["comment"] = detail
            strPayload["epistemic_role"] = epistemicRole
            strPayload["chapter_title"] = chapterTitle
        }
        guard let client, bookId > 0 else {
            enqueueOutbox(.cognitionFeedback(opId: UUID().uuidString, bookId: bookId, chapter: chapter, payload: strPayload))
            return true
        }
        var body: [String: Any] = strPayload
        body["book_id"] = bookId
        body["chapter_index"] = chapter
        do {
            try await client.postVoid("api/books/cognition/feedback", json: body, owner: true)
            if kind != "save_thought" {
                books.local.clearEnhancements(bookId: bookId)
            }
            return true
        } catch {
            if Self.isOfflineNetworkError(error) {
                enqueueOutbox(.cognitionFeedback(opId: UUID().uuidString, bookId: bookId, chapter: chapter, payload: strPayload))
                return true
            }
            return false
        }
    }

    func setBookSpoilerMode(bookId: Int, mode: String) async {
        guard let client else { return }
        _ = try? await client.postVoid("api/books/\(bookId)/compile", json: ["action": "set_spoiler_mode", "spoiler_mode": mode], owner: true)
        books.local.clearEnhancements(bookId: bookId)
    }

    func downloadBookForOffline(_ book: LibraryBook) async {
        do {
            _ = try await ensureBookLocal(book)
            showNotice("《\(book.displayTitle)》已存到本机")
        } catch {
            showNotice(error.localizedDescription)
        }
    }

    func deleteLocalBook(_ book: LibraryBook) {
        if book.isLocalOnlyImport {
            books.local.removeBook(bookId: book.id, ext: book.localExt)
            books.clearCover(book.id)
            books.outbox.removeAll(forBookId: book.id)
            books.outboxCount = books.outbox.count
            books.library.removeAll { $0.id == book.id }
            if books.activeReader?.id == book.id { books.activeReader = nil }
            snapshotCache.remove(for: Self.bookReadingCacheKey(book.id))
            saveBookLibrarySnapshot()
            BookSpotlightIndexer.remove(bookId: book.id)
            BookWidgetSync.sync(book: books.continueBook, localStore: books.local)
            books.localTick &+= 1
            showNotice("已删除本机导入的书籍")
            return
        }
        books.local.deleteLocal(bookId: book.id, ext: book.localExt)
        books.localTick &+= 1
        showNotice("已清掉本机缓存，书还在箱庭书库里")
    }

    func bookCover(_ book: LibraryBook) async -> ShuxiImage? {
        if let img = books.cachedCover(book.id) { return img }
        if let data = books.local.cachedCover(bookId: book.id), let img = ShuxiImage(data: data) {
            books.storeCover(img, id: book.id)
            return img
        }
        guard !book.coverUrl.isEmpty, let client else { return nil }
        guard let data = try? await client.getData("api/books/\(book.id)/cover", owner: true),
              let img = ShuxiImage(data: data) else { return nil }
        books.local.saveCover(data, bookId: book.id)
        books.storeCover(img, id: book.id)
        return img
    }

    func importBook(_ url: URL) async throws -> LibraryBook {
        guard let client else { throw LifeFailure.notConfigured }
        let ext = url.pathExtension.lowercased()
        guard BookLocalStore.uploadExts.contains(ext) else { throw BooksFailure.unsupported(ext) }
        books.importing = true
        defer { books.importing = false }

        let dir = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString, isDirectory: true)
        try FileManager.default.createDirectory(at: dir, withIntermediateDirectories: true)
        defer { try? FileManager.default.removeItem(at: dir) }
        let copy = dir.appendingPathComponent("book").appendingPathExtension(ext)
        let body = dir.appendingPathComponent("upload")
        let boundary = "Hakoniwa-\(UUID().uuidString)"
        let epoch = authEpoch
        try await Task.detached(priority: .userInitiated) {
            let accessed = url.startAccessingSecurityScopedResource()
            defer { if accessed { url.stopAccessingSecurityScopedResource() } }
            try BookLocalStore.copyImportedFile(url, to: copy)
            try BookLocalStore.writeMultipart(source: copy, filename: url.lastPathComponent, to: body, boundary: boundary)
        }.value
        guard epoch == authEpoch else { throw CancellationError() }
        do {
            let out = try await client.postMultipartFile("api/books/upload", bodyFile: body, boundary: boundary, as: BookUploadEnvelope.self)
            guard epoch == authEpoch else { throw CancellationError() }
            let book = out.book
            books.library.removeAll { $0.id == book.id }
            books.library.insert(book, at: 0)
            saveBookLibrarySnapshot()
            _ = try books.local.install(tempFile: copy, bookId: book.id, ext: book.localExt)
            books.localTick &+= 1
            if book.localExt == "txt" && book.openableInReader {
                _ = try? await books.local.download(book: book, client: client) { _ in }
            }
            BookSpotlightIndexer.index(books: books.library, localStore: books.local)
            return book
        } catch {
            handleAuthErrorIfNeeded(error)
            guard Self.isOfflineNetworkError(error) else { throw error }
            // 离线兜底：先收进本机永久书库，联网后自动上传回箱庭并无缝合流
            let tempId = books.nextLocalTempID()
            let installed = try books.local.install(tempFile: copy, bookId: tempId, ext: ext)
            let stem = (url.lastPathComponent as NSString).deletingPathExtension
            if ext == "txt" {
                let store = books.local
                _ = try await Task.detached(priority: .userInitiated) {
                    try store.ensureVirtualEPUBForLocalTXT(bookId: tempId, title: stem)
                }.value
            }
            let localBook = LibraryBook(id: tempId, title: stem, authors: "", fileExtension: ext, readable: BookLocalStore.readerExts.contains(ext))
            books.library.insert(localBook, at: 0)
            saveBookLibrarySnapshot()
            books.localTick &+= 1
            enqueueOutbox(.importLocalBook(opId: UUID().uuidString, localBookId: tempId, localPath: installed.path, filename: url.lastPathComponent))
            showNotice("当前离线，已先存入本机，联网后自动上传书库")
            return localBook
        }
    }


    /// 先把 Finder/文件选择器里的书做成 Mac 本机副本；不上传、不排队，等用户明确点「同步到书库」。
    /// 返回的临时书使用负编号，云端真正入库后由 importLocalBook Outbox 无缝换号。
    @discardableResult
    func importBookToLocal(_ url: URL) async throws -> LibraryBook {
        let ext = url.pathExtension.lowercased()
        guard BookLocalStore.uploadExts.contains(ext) else { throw BooksFailure.unsupported(ext) }
        books.importing = true
        defer { books.importing = false }
        let dir = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString, isDirectory: true)
        try FileManager.default.createDirectory(at: dir, withIntermediateDirectories: true)
        defer { try? FileManager.default.removeItem(at: dir) }
        let copy = dir.appendingPathComponent("book").appendingPathExtension(ext)
        try await Task.detached(priority: .userInitiated) {
            let accessed = url.startAccessingSecurityScopedResource()
            defer { if accessed { url.stopAccessingSecurityScopedResource() } }
            try BookLocalStore.copyImportedFile(url, to: copy)
        }.value
        let tempId = books.nextLocalTempID()
        let installed = try books.local.install(tempFile: copy, bookId: tempId, ext: ext)
        let stem = (url.lastPathComponent as NSString).deletingPathExtension
        if ext == "txt" {
            let store = books.local
            _ = try await Task.detached(priority: .userInitiated) {
                try store.ensureVirtualEPUBForLocalTXT(bookId: tempId, title: stem)
            }.value
        }
        var localBook = LibraryBook(id: tempId, title: stem, authors: "", fileExtension: ext, readable: BookLocalStore.readerExts.contains(ext))
        localBook.fileExists = true
        localBook.fileName = url.lastPathComponent
        localBook.fileSize = Int((try? FileManager.default.attributesOfItem(atPath: installed.path)[.size] as? NSNumber)?.int64Value ?? 0)
        books.library.removeAll { $0.id == tempId }
        books.library.insert(localBook, at: 0)
        saveBookLibrarySnapshot()
        books.localTick &+= 1
        showNotice("《\(localBook.displayTitle)》已先存到这台 Mac")
        return localBook
    }

    /// 用户明确选择同步后，才把本机临时书放进上传 Outbox；原文件与本机副本都不因失败被删除。
    func syncLocalBookToCloud(_ book: LibraryBook) async {
        guard book.id < 0, book.localExt != "manga" else { return }
        let path = books.local.localURL(for: book.id, ext: book.localExt).path
        guard FileManager.default.fileExists(atPath: path) else {
            showNotice("本机副本不在了，请重新导入")
            return
        }
        enqueueOutbox(.importLocalBook(opId: UUID().uuidString, localBookId: book.id, localPath: path, filename: book.fileName.isEmpty ? "\(book.displayTitle).\(book.localExt)" : book.fileName))
        showNotice("已加入同步队列，联网后上传到箱庭书库")
        await flushBookOutbox()
    }

    func deleteBook(_ book: LibraryBook) async throws {
        if book.id > 0 {
            guard let client else { throw LifeFailure.notConfigured }
            let epoch = authEpoch
            do {
                let deleted = try await client.delete("api/books/\(book.id)", as: BookDeleteEnvelope.self, owner: true)
                guard deleted.id == book.id else { throw LifeFailure.decode }
            } catch LifeFailure.http(404, _) {
                // 另一端已从书库删除，清理同一册的本机文件与快照。
            }
            guard epoch == authEpoch else { return }
        }
        books.local.removeBook(bookId: book.id, ext: book.localExt)
        books.clearCover(book.id)
        books.outbox.removeAll(forBookId: book.id)
        books.outboxCount = books.outbox.count
        books.library.removeAll { $0.id == book.id }
        if books.activeReader?.id == book.id { books.activeReader = nil }
        snapshotCache.remove(for: Self.bookReadingCacheKey(book.id))
        saveBookLibrarySnapshot()
        BookSpotlightIndexer.remove(bookId: book.id)
        BookWidgetSync.sync(book: books.continueBook, localStore: books.local)
        books.localTick &+= 1
    }

    private func saveBookLibrarySnapshot() {
        if let data = try? JSONEncoder().encode(BookLibraryEnvelope(books: books.library)) {
            snapshotCache.save(data, for: Self.booksLibraryCacheKey)
        }
    }

    func addBookBookmark(bookId: Int, cfi: String, fraction: Double, chapter: String, excerpt: String) async throws -> BookBookmark {
        let localFallback = { () -> BookBookmark in
            let tempId = self.books.nextLocalTempID()
            let mark = BookBookmark(id: tempId, cfi: cfi, fraction: fraction, chapterTitle: chapter, excerpt: excerpt, createdAt: ISO8601DateFormatter().string(from: Date()))
            self.updateBookBookmarks(bookId) { marks in
                marks.removeAll { $0.cfi == cfi }
                marks.append(mark)
            }
            self.enqueueOutbox(.addBookmark(opId: UUID().uuidString, localId: tempId, bookId: bookId, cfi: cfi, fraction: fraction, chapter: chapter, excerpt: excerpt))
            return mark
        }
        guard let client, bookId > 0 else { return localFallback() }
        let epoch = authEpoch
        do {
            let out = try await client.post(
                "api/books/\(bookId)/bookmarks",
                json: ["cfi": cfi, "fraction": fraction, "chapter_title": chapter, "excerpt": excerpt],
                as: BookBookmarkEnvelope.self, owner: true
            )
            guard epoch == authEpoch else { throw CancellationError() }
            updateBookBookmarks(bookId) { marks in
                marks.removeAll { $0.id == out.bookmark.id }
                marks.append(out.bookmark)
            }
            return out.bookmark
        } catch {
            handleAuthErrorIfNeeded(error)
            if Self.isOfflineNetworkError(error) { return localFallback() }
            throw error
        }
    }

    func deleteBookBookmark(bookId: Int, bookmarkId: Int) async throws {
        let bookmarkId = books.syncedBookmarks[bookmarkId] ?? bookmarkId
        if bookmarkId < 0 || bookId <= 0 || client == nil {
            updateBookBookmarks(bookId) { $0.removeAll { $0.id == bookmarkId } }
            enqueueOutbox(.deleteBookmark(opId: UUID().uuidString, bookId: bookId, bookmarkId: bookmarkId))
            return
        }
        guard let client else { throw LifeFailure.notConfigured }
        let epoch = authEpoch
        do {
            try await client.deleteVoid("api/books/\(bookId)/bookmarks/\(bookmarkId)", owner: true)
        } catch LifeFailure.http(404, _) {
            // 另一端已经取消同一书签。
        } catch {
            handleAuthErrorIfNeeded(error)
            if Self.isOfflineNetworkError(error) {
                updateBookBookmarks(bookId) { $0.removeAll { $0.id == bookmarkId } }
                enqueueOutbox(.deleteBookmark(opId: UUID().uuidString, bookId: bookId, bookmarkId: bookmarkId))
                return
            }
            throw error
        }
        guard epoch == authEpoch else { throw CancellationError() }
        updateBookBookmarks(bookId) { $0.removeAll { $0.id == bookmarkId } }
    }

    private func updateBookBookmarks(_ bookId: Int, change: (inout [BookBookmark]) -> Void) {
        let key = Self.bookReadingCacheKey(bookId)
        var reading = snapshotCache.load(BookReadingEnvelope.self, for: key)
            ?? BookReadingEnvelope(book: nil, state: BookReadingState(), highlights: [])
        change(&reading.bookmarks)
        if let raw = try? JSONEncoder().encode(reading) { snapshotCache.save(raw, for: key) }
    }

    // MARK: - 阅读进度

    /// 本机已下载时直接恢复快照。书架可能比上次打开时的快照更新，未上传的位置优先。
    func localBookReading(_ book: LibraryBook) -> BookReadingEnvelope {
        var out = snapshotCache.load(BookReadingEnvelope.self, for: Self.bookReadingCacheKey(book.id))
            ?? BookReadingEnvelope(book: nil, state: BookReadingState(), highlights: [])
        let latest = books.library.first { $0.id == book.id }?.reading ?? book.reading
        out.state.mergeShelfPosition(latest)
        if let p = books.local.pendingProgress()[book.id] {
            out.state.apply(p)
        }
        return out
    }

    func remoteBookReading(_ book: LibraryBook, timeout: TimeInterval = 8) async -> BookReadingEnvelope? {
        guard let client, book.id > 0 else { return nil }
        let epoch = authEpoch
        let key = Self.bookReadingCacheKey(book.id)
        await flushAllOfflineBookData(only: book.id)
        guard epoch == authEpoch, !Task.isCancelled, !books.flushingOutbox, books.outboxCount == 0,
              books.local.pendingProgress()[book.id] == nil else { return nil }
        let before = snapshotCache.loadData(for: key)
        let pair: (value: BookReadingEnvelope, raw: Data)
        do {
            pair = try await client.getWithRaw(
                "api/books/\(book.id)/reading?client=\(Self.readingClientID)",
                as: BookReadingEnvelope.self,
                owner: true,
                timeout: timeout
            )
        } catch {
            if epoch == authEpoch { handleAuthErrorIfNeeded(error) }
            return nil
        }
        guard !Task.isCancelled, epoch == authEpoch, snapshotCache.loadData(for: key) == before,
              books.local.pendingProgress()[book.id] == nil else { return nil }
        var result = pair.value
        books.confirmedBookCFI[book.id] = result.state.cfi
        let local = localBookReading(book).state
        // 迟到的空响应或同章听书摘要可以更新笔记和偏好，但不能抹掉本机书页。
        let incoming = result.state
        if local.hasPosition && (!incoming.hasPosition ||
            BookReadingState.readDate(local.lastReadAt) > BookReadingState.readDate(incoming.lastReadAt) ||
            BookReadingState.keepsPage(local.cfi, incoming: incoming.cfi, chapter: incoming.currentChapterIndex)) {
            result.state.cfi = local.cfi
            result.state.fraction = local.fraction
            result.state.chapterTitle = local.chapterTitle
            result.state.currentChapterIndex = local.currentChapterIndex
            result.state.lastReadAt = local.lastReadAt
        }
        if let data = try? JSONEncoder().encode(result) { snapshotCache.save(data, for: key) }
        return result
    }

    /// 阅读器上报：先落本机，再尽力报给服务端；报不上就等下次联网或回前台。
    @discardableResult
    func reportBookProgress(_ p: PendingBookProgress) -> Task<Void, Never> {
        let key = Self.bookReadingCacheKey(p.bookId)
        var cached = snapshotCache.load(BookReadingEnvelope.self, for: key)
            ?? BookReadingEnvelope(book: nil, state: BookReadingState(), highlights: [])
        let index = books.library.firstIndex(where: { $0.id == p.bookId })
        if let index { cached.state.mergeShelfPosition(books.library[index].reading) }
        let priorCFI = books.confirmedBookCFI[p.bookId] ?? (cached.state.cfi.isEmpty ? nil : cached.state.cfi)
        cached.state.apply(p)
        var pending = p
        if pending.baseCfi == nil, let priorCFI {
            pending.baseCfi = priorCFI
        }
        if !p.cfi.isEmpty || p.chapterIndex != nil {
            pending.cfi = cached.state.cfi
            pending.fraction = cached.state.fraction
            pending.chapterTitle = cached.state.chapterTitle
            pending.chapterIndex = cached.state.currentChapterIndex
        }
        books.local.enqueue(pending)
        if let raw = try? JSONEncoder().encode(cached) { snapshotCache.save(raw, for: key) }
        if let index, !p.cfi.isEmpty || p.chapterIndex != nil {
            books.library[index].reading.applyPosition(pending)
            BookWidgetSync.sync(book: books.library[index], localStore: books.local)
        }
        return Self.startProgressFlush(self, bookId: p.bookId) { [weak self] id in
            await self?.flushPendingBookProgress(only: id)
        }
    }

    /// 同一本书的补传任务合并成一个，避免连点翻页堆出一串互相抢锁的空跑。
    /// 合并后的任务会先等前一轮补传落定，再把这本书的待报一次报完，
    /// 所以关书、「留在这台设备」都能 await 它拿到确定结果。
    private static func startProgressFlush(
        _ model: ShuxiModel,
        bookId: Int,
        _ body: @escaping @MainActor (Int) async -> Void
    ) -> Task<Void, Never> {
        model.books.progressFlushTasks[bookId]?.cancel()
        let done = Task { @MainActor in
            // 取消只是「别再来了」：正在跑的那一轮不会因此停手，
            // 所以要先等 flushing 落回 false，否则两笔写入的先后就反了。
            for _ in 0..<600 {
                guard model.books.flushing else { break }
                try? await Task.sleep(for: .milliseconds(10))
            }
            guard !Task.isCancelled else { return }
            await body(bookId)
        }
        model.books.progressFlushTasks[bookId] = done
        return done
    }

    /// 用户明确选择「留在这台设备」：带 force_position 覆盖另一端的位置。
    ///
    /// 服务端只在 `client_updated_at` 比它记的更晚 30 秒以上、且没带 force_position 时才判冲突；
    /// 所以这一条必须同时写时间戳和 force_position，否则下一次普通补传还会再撞一次冲突。
    @discardableResult
    func forceSyncBookProgress(_ pending: PendingBookProgress) async -> Bool {
        guard let client, pending.bookId > 0 else { return false }
        // 冲突被退回时那条待报已经出了队列，这里用调用方给的当前进度重新排一次，
        // 保证用户选「留在这里」之后阅读时长不会凭空丢掉。
        books.local.enqueue(pending)
        guard let queued = books.local.pendingProgress()[pending.bookId] else {
            showNotice("进度未同步，请稍后再试")
            return false
        }
        // enqueue 会把已有待报合并进来，秒数与位置都取合并后的那条；
        // body 里带 force_position 时时间戳另取现在，避免被当成旧位置又退回来。
        let p = queued
        let secs = queued.reportableSeconds
        // 上一次普通补传可能还在跑：不等它结束就直接 PUT，两笔写入的先后就反了，
        // 服务端会拿旧的那一笔来判冲突，用户选的「留在这里」反而被退回。
        await waitForBookProgressFlush(p.bookId)
        guard let receipt = try? await client.put(
            "api/books/\(p.bookId)/reading",
            json: p.body(seconds: secs, forcePosition: true),
            as: BookProgressReceipt.self,
            owner: true
        ), receipt.ok, !receipt.positionConflict else {
            showNotice("进度未同步，请稍后再试")
            return false
        }
        var cached = snapshotCache.load(BookReadingEnvelope.self, for: Self.bookReadingCacheKey(p.bookId))
            ?? BookReadingEnvelope(book: nil, state: BookReadingState(), highlights: [])
        cached.state.apply(p)
        if let raw = try? JSONEncoder().encode(cached) {
            snapshotCache.save(raw, for: Self.bookReadingCacheKey(p.bookId))
        }
        if let index = books.library.firstIndex(where: { $0.id == p.bookId }) {
            books.library[index].reading.applyPosition(p)
            saveBookLibrarySnapshot()
        }
        let confirmedCfi = receipt.state.cfi.isEmpty ? p.cfi : receipt.state.cfi
        if !confirmedCfi.isEmpty {
            books.confirmedBookCFI[p.bookId] = confirmedCfi
        }
        books.pendingConflict = nil
        // 位置已经由这台设备定下，秒数也报完了：整条出队列，不留零秒的空条目。
        books.local.acknowledge(p, seconds: secs, clearsRevision: true, confirmedCfi: confirmedCfi.isEmpty ? nil : confirmedCfi)
        return true
    }

    /// 用户选择跳到另一端的位置：本机不再有自己的位置要守，直接清掉待报队列并更新服务端基线。
    func acceptRemoteBookProgress(bookId: Int, remoteCfi: String? = nil) {
        if let remoteCfi, !remoteCfi.isEmpty {
            books.confirmedBookCFI[bookId] = remoteCfi
        } else if let conflict = books.pendingConflict, conflict.bookId == bookId, !conflict.remote.cfi.isEmpty {
            books.confirmedBookCFI[bookId] = conflict.remote.cfi
        }
        books.pendingConflict = nil
        books.local.removePending(bookId: bookId)
    }

    /// 等这本书已经在跑的补传结束；没有在跑的任务就立刻返回。
    /// 关书、「留在这台设备」都要在补传落定之后再写，否则两笔写入的先后会反过来。
    ///
    /// 只认这本书自己那个任务，不等别人的：`flushing` 是一把全局锁，
    /// 拿它当「补传结束」的信号会被别的书的补传拖着，关书就会一直等到超时。
    func waitForBookProgressFlush(_ bookId: Int) async {
        guard let running = books.progressFlushTasks[bookId] else { return }
        await running.value
        if books.progressFlushTasks[bookId] == running { books.progressFlushTasks[bookId] = nil }
    }

    func flushPendingBookProgress(only bookId: Int? = nil) async {
        guard let client, !books.flushing else { return }
        books.flushing = true
        defer { books.flushing = false }
        let all = books.local.pendingProgress()
        let targets = all.values.sorted { $0.bookId < $1.bookId }.filter { ($0.bookId > 0) && (bookId == nil || $0.bookId == bookId) }
        for target in targets {
            while let p = books.local.pendingProgress()[target.bookId] {
                let secs = p.reportableSeconds
                guard secs >= PendingBookProgress.minReportSeconds || p.hasPositionOrPrefs else {
                    // 既无位置/偏好变动，停留零头也不足一秒：这一轮无需空跑。
                    break
                }
                do {
                    let receipt = try await client.put(
                        "api/books/\(p.bookId)/reading",
                        json: p.body(seconds: secs),
                        as: BookProgressReceipt.self,
                        owner: true
                    )
                    guard receipt.ok else { break }
                    if receipt.positionConflict, let remote = receipt.remoteState ?? (receipt.state.cfi.isEmpty ? nil : receipt.state) {
                        books.pendingConflict = (bookId: p.bookId, remote: remote)
                        // 仅清掉被退回的这一版；若在途期间用户又翻到了新页，保留新页待用户决策。
                        books.local.resolveConflict(sent: p, countedSeconds: receipt.countedSeconds)
                        break
                    } else {
                        let confirmedCfi = receipt.state.cfi.isEmpty ? p.cfi : receipt.state.cfi
                        if !confirmedCfi.isEmpty {
                            books.confirmedBookCFI[p.bookId] = confirmedCfi
                        }
                        // 报成功后再扣：报的期间如果又翻到新页，扣的是这一条自己的零头，
                        // 并把基线推进到刚确认的位置，新页随后再报不会自撞冲突。
                        books.local.acknowledge(p, seconds: secs, confirmedCfi: confirmedCfi.isEmpty ? nil : confirmedCfi)
                    }
                } catch {
                    handleAuthErrorIfNeeded(error)
                    if case let LifeFailure.http(code, _) = error, code == 404 {
                        books.local.removePending(bookId: p.bookId)
                    }
                    break
                }
            }
        }
    }

    // MARK: - 划线与想法（支持离线 Outbox）

    func addBookHighlight(bookId: Int, cfi: String, quote: String, chapterTitle: String, color: String = "amber") async throws -> BookHighlight {
        let localFallback = { () -> BookHighlight in
            let tempId = self.books.nextLocalTempID()
            let h = BookHighlight(id: tempId, cfi: cfi, quote: quote, note: "", chapterTitle: chapterTitle, color: color)
            self.updateCachedHighlights(bookId) { $0.insert(h, at: 0) }
            self.bumpHighlightCount(bookId: bookId, by: 1)
            self.enqueueOutbox(.addHighlight(opId: UUID().uuidString, localId: tempId, bookId: bookId, cfi: cfi, quote: quote, chapterTitle: chapterTitle, color: color))
            return h
        }
        guard let client, bookId > 0 else { return localFallback() }
        do {
            let out = try await client.post(
                "api/books/\(bookId)/highlights",
                json: ["cfi": cfi, "quote": quote, "chapter_title": chapterTitle, "color": color],
                as: BookHighlightEnvelope.self,
                owner: true
            )
            updateCachedHighlights(bookId) { list in
                list.removeAll { $0.id == out.highlight.id }
                list.insert(out.highlight, at: 0)
            }
            bumpHighlightCount(bookId: bookId, by: 1)
            return out.highlight
        } catch {
            handleAuthErrorIfNeeded(error)
            if Self.isOfflineNetworkError(error) { return localFallback() }
            throw error
        }
    }

    func updateBookHighlight(bookId: Int, highlightId: Int, note: String? = nil, color: String? = nil) async throws -> BookHighlight {
        let highlightId = books.syncedHighlights[highlightId] ?? highlightId
        let applyLocal = { () -> BookHighlight in
            var updated = BookHighlight(id: highlightId, cfi: "", quote: "", note: note ?? "", chapterTitle: "", color: color ?? "amber")
            self.updateCachedHighlights(bookId) { list in
                if let idx = list.firstIndex(where: { $0.id == highlightId }) {
                    if let note { list[idx].note = note }
                    if let color { list[idx].color = color }
                    updated = list[idx]
                }
            }
            self.enqueueOutbox(.updateHighlight(opId: UUID().uuidString, bookId: bookId, highlightId: highlightId, note: note, color: color))
            return updated
        }
        guard let client, bookId > 0, highlightId > 0 else { return applyLocal() }
        var body: [String: Any] = [:]
        if let note { body["note"] = note }
        if let color { body["color"] = color }
        do {
            let out = try await client.patch("api/books/\(bookId)/highlights/\(highlightId)", json: body, as: BookHighlightEnvelope.self, owner: true)
            updateCachedHighlights(bookId) { list in
                if let idx = list.firstIndex(where: { $0.id == out.highlight.id }) { list[idx] = out.highlight }
            }
            return out.highlight
        } catch {
            handleAuthErrorIfNeeded(error)
            if Self.isOfflineNetworkError(error) { return applyLocal() }
            throw error
        }
    }

    func deleteBookHighlight(bookId: Int, highlightId: Int) async throws {
        let highlightId = books.syncedHighlights[highlightId] ?? highlightId
        if highlightId < 0 || bookId <= 0 || client == nil {
            updateCachedHighlights(bookId) { $0.removeAll { $0.id == highlightId } }
            bumpHighlightCount(bookId: bookId, by: -1)
            enqueueOutbox(.deleteHighlight(opId: UUID().uuidString, bookId: bookId, highlightId: highlightId))
            return
        }
        guard let client else { throw LifeFailure.notConfigured }
        do {
            try await client.deleteVoid("api/books/\(bookId)/highlights/\(highlightId)", owner: true)
            updateCachedHighlights(bookId) { $0.removeAll { $0.id == highlightId } }
            bumpHighlightCount(bookId: bookId, by: -1)
        } catch {
            handleAuthErrorIfNeeded(error)
            if Self.isOfflineNetworkError(error) {
                updateCachedHighlights(bookId) { $0.removeAll { $0.id == highlightId } }
                bumpHighlightCount(bookId: bookId, by: -1)
                enqueueOutbox(.deleteHighlight(opId: UUID().uuidString, bookId: bookId, highlightId: highlightId))
                return
            }
            throw error
        }
    }

    private func updateCachedHighlights(_ bookId: Int, change: (inout [BookHighlight]) -> Void) {
        let key = Self.bookReadingCacheKey(bookId)
        var reading = snapshotCache.load(BookReadingEnvelope.self, for: key)
            ?? BookReadingEnvelope(book: nil, state: BookReadingState(), highlights: [])
        change(&reading.highlights)
        if let raw = try? JSONEncoder().encode(reading) { snapshotCache.save(raw, for: key) }
    }

    private func bumpHighlightCount(bookId: Int, by delta: Int) {
        if let i = books.library.firstIndex(where: { $0.id == bookId }) {
            books.library[i].reading.highlightsCount = max(0, books.library[i].reading.highlightsCount + delta)
        }
    }

    // MARK: - 搜书（Z-Library）与微信读书

    func searchBooks(_ query: String, ext: String = "") {
        let q = query.trimmingCharacters(in: .whitespacesAndNewlines)
        books.clearSearch()
        guard !q.isEmpty else { return }
        books.searchTerm = q
        guard let client else {
            books.searchError = "连接书库后再试"
            return
        }
        books.searching = true
        let path = Self.searchPath(query: q, ext: ext)
        let epoch = authEpoch
        books.searchTask = Task { [weak self] in
            let result: Result<BookSearchEnvelope, Error>
            do { result = .success(try await client.get(path, as: BookSearchEnvelope.self, owner: true)) }
            catch { result = .failure(error) }
            guard let self, !Task.isCancelled, self.authEpoch == epoch else { return }
            self.books.searching = false
            self.books.searchTask = nil
            switch result {
            case .success(let out):
                self.books.searchResults = out.books
                if out.books.isEmpty { self.books.searchError = "没有找到匹配的书，试试其他书名或作者" }
            case .failure(let error):
                self.handleAuthErrorIfNeeded(error)
                self.books.searchError = error.localizedDescription
            }
        }
    }

    static func searchPath(query: String, ext: String) -> String {
        var components = URLComponents()
        components.path = "api/books/search"
        var items = [URLQueryItem(name: "q", value: query)]
        if !ext.isEmpty { items.append(URLQueryItem(name: "ext", value: ext)) }
        items.append(URLQueryItem(name: "count", value: "20"))
        components.queryItems = items
        return (components.string ?? "").replacingOccurrences(of: "+", with: "%2B")
    }

    /// 从搜索结果下载进箱庭书库，再存一份到本机；不顺手推微信读书（要推在书架长按里点）。
    @discardableResult
    func fetchSearchedBook(_ item: BookSearchItem) async -> LibraryBook? {
        guard let client, !books.fetchingRefs.contains(item.ref) else { return nil }
        books.fetchingRefs.insert(item.ref)
        defer { books.fetchingRefs.remove(item.ref) }
        do {
            let out = try await client.post(
                "api/books/download",
                json: [
                    "ref": item.ref, "send_to_weread": false, "title": item.title, "authors": item.authorsText,
                    "extension": item.fileExtension, "year": item.year, "language": item.language,
                ],
                as: BookDownloadEnvelope.self,
                owner: true
            )
            let book = out.book
            books.library.removeAll { $0.id == book.id }
            books.library.insert(book, at: 0)
            if book.openableInReader {
                _ = try? await ensureBookLocal(book)
            }
            showNotice("《\(book.displayTitle)》已入箱庭")
            return book
        } catch {
            showNotice(error.localizedDescription)
            return nil
        }
    }

    func sendBookToWeread(_ book: LibraryBook) async {
        guard let client else { return }
        do {
            let out = try await client.post("api/books/\(book.id)/weread", json: ["force": book.wereadSent], as: BookDownloadEnvelope.self, owner: true)
            if let i = books.library.firstIndex(where: { $0.id == book.id }) {
                var updated = out.book
                updated.reading = books.library[i].reading
                books.library[i] = updated
            }
            showNotice("已推到微信读书")
        } catch {
            showNotice(error.localizedDescription)
        }
    }

    // MARK: - 离线 Outbox 自动排空

    static func isOfflineNetworkError(_ error: Error) -> Bool {
        if let ue = error as? URLError {
            return [.notConnectedToInternet, .networkConnectionLost, .timedOut, .cannotFindHost, .cannotConnectToHost, .dnsLookupFailed, .dataNotAllowed].contains(ue.code)
        }
        let ns = error as NSError
        return ns.domain == NSURLErrorDomain
    }

    func flushAllOfflineBookData(only bookId: Int? = nil) async {
        await flushBookOutbox()
        await flushPendingBookProgress(only: bookId)
        if let client {
            await books.mangaStore.flushOutbox(client: client)
        }
    }

    /// 离线写入的入队入口：断网时也要落盘，联网那一刻由重连补传推上去。
    func enqueueOutbox(_ op: BookOutboxOp) {
        books.outbox.enqueue(op)
        books.outboxCount = books.outbox.count
    }

    func flushBookOutbox() async {
        guard let client, !books.flushingOutbox else { return }
        books.flushingOutbox = true
        defer {
            books.flushingOutbox = false
            books.outboxCount = books.outbox.count
        }
        var deferredOpIDs: Set<String> = []
        while let op = books.outbox.all().first(where: { !deferredOpIDs.contains($0.id) }) {
            let pendingImportBookIDs: Set<Int> = Set(books.outbox.all().compactMap { item in
                if case let .importLocalBook(_, localBookId, _, _) = item { return localBookId }
                return nil
            })
            let libraryBookIDs: Set<Int> = Set(books.library.map(\.id))
            func shouldDeferLocal(_ bookId: Int) -> Bool {
                bookId < 0 && (pendingImportBookIDs.contains(bookId) || libraryBookIDs.contains(bookId))
            }
            do {
                switch op {
                case let .addHighlight(opId, localId, bookId, cfi, quote, chapterTitle, color):
                    if shouldDeferLocal(bookId) { deferredOpIDs.insert(opId); continue }
                    guard bookId > 0 else { books.outbox.remove(opId: opId); continue }
                    let out = try await client.post(
                        "api/books/\(bookId)/highlights",
                        json: ["op_id": opId, "cfi": cfi, "quote": quote, "chapter_title": chapterTitle, "color": color],
                        as: BookHighlightEnvelope.self, owner: true
                    )
                    books.syncedHighlights[localId] = out.highlight.id
                    updateCachedHighlights(bookId) { list in
                        if let i = list.firstIndex(where: { $0.id == localId }) { list[i].id = out.highlight.id }
                    }
                    books.outbox.remapHighlightID(bookId: bookId, localId: localId, serverId: out.highlight.id)
                    books.outbox.remove(opId: opId)

                case let .updateHighlight(opId, bookId, hid, note, color):
                    if shouldDeferLocal(bookId) { deferredOpIDs.insert(opId); continue }
                    guard bookId > 0, hid > 0 else { books.outbox.remove(opId: opId); continue }
                    var body: [String: Any] = [:]
                    if let note { body["note"] = note }
                    if let color { body["color"] = color }
                    _ = try await client.patch("api/books/\(bookId)/highlights/\(hid)", json: body, as: BookHighlightEnvelope.self, owner: true)
                    books.outbox.remove(opId: opId)

                case let .deleteHighlight(opId, bookId, hid):
                    if shouldDeferLocal(bookId) { deferredOpIDs.insert(opId); continue }
                    guard bookId > 0, hid > 0 else { books.outbox.remove(opId: opId); continue }
                    do { try await client.deleteVoid("api/books/\(bookId)/highlights/\(hid)", owner: true) }
                    catch LifeFailure.http(404, _) {}
                    books.outbox.remove(opId: opId)

                case let .addBookmark(opId, localId, bookId, cfi, fraction, chapter, excerpt):
                    if shouldDeferLocal(bookId) { deferredOpIDs.insert(opId); continue }
                    guard bookId > 0 else { books.outbox.remove(opId: opId); continue }
                    let out = try await client.post(
                        "api/books/\(bookId)/bookmarks",
                        json: ["cfi": cfi, "fraction": fraction, "chapter_title": chapter, "excerpt": excerpt],
                        as: BookBookmarkEnvelope.self, owner: true
                    )
                    books.syncedBookmarks[localId] = out.bookmark.id
                    updateBookBookmarks(bookId) { list in
                        if let i = list.firstIndex(where: { $0.id == localId }) { list[i].id = out.bookmark.id }
                    }
                    books.outbox.remapBookmarkID(bookId: bookId, localId: localId, serverId: out.bookmark.id)
                    books.outbox.remove(opId: opId)

                case let .deleteBookmark(opId, bookId, bmid):
                    if shouldDeferLocal(bookId) { deferredOpIDs.insert(opId); continue }
                    guard bookId > 0, bmid > 0 else { books.outbox.remove(opId: opId); continue }
                    do { try await client.deleteVoid("api/books/\(bookId)/bookmarks/\(bmid)", owner: true) }
                    catch LifeFailure.http(404, _) {}
                    books.outbox.remove(opId: opId)

                case let .cognitionFeedback(opId, bookId, chapter, payload):
                    if shouldDeferLocal(bookId) { deferredOpIDs.insert(opId); continue }
                    guard bookId > 0 else { books.outbox.remove(opId: opId); continue }
                    var body: [String: Any] = payload
                    body["book_id"] = bookId
                    body["chapter_index"] = chapter
                    try await client.postVoid("api/books/cognition/feedback", json: body, owner: true)
                    books.outbox.remove(opId: opId)

                case let .updateMetadata(opId, bookId, title, authors, readingStatus, shelfTags):
                    if shouldDeferLocal(bookId) { deferredOpIDs.insert(opId); continue }
                    guard bookId > 0 else { books.outbox.remove(opId: opId); continue }
                    var body: [String: Any] = [:]
                    if let title { body["title"] = title }
                    if let authors { body["authors"] = authors }
                    if let readingStatus { body["reading_status"] = readingStatus }
                    if let shelfTags { body["shelf_tags"] = shelfTags }
                    _ = try await client.patch("api/books/\(bookId)", json: body, as: BookUpdateEnvelope.self, owner: true)
                    books.outbox.remove(opId: opId)

                case let .importLocalBook(opId, localBookId, localPath, filename):
                    // 正在阅读时延后移交，但不阻塞其他书的发件箱同步。
                    if books.activeReader?.id == localBookId {
                        deferredOpIDs.insert(opId)
                        continue
                    }
                    let srcURL = URL(fileURLWithPath: localPath)
                    guard FileManager.default.fileExists(atPath: srcURL.path) else {
                        books.outbox.remove(opId: opId)
                        continue
                    }
                    let tmp = FileManager.default.temporaryDirectory.appendingPathComponent("outbox-\(UUID().uuidString)")
                    let boundary = "Hakoniwa-\(UUID().uuidString)"
                    defer { try? FileManager.default.removeItem(at: tmp) }
                    try await Task.detached(priority: .utility) {
                        try BookLocalStore.writeMultipart(source: srcURL, filename: filename, to: tmp, boundary: boundary)
                    }.value
                    let out = try await client.postMultipartFile("api/books/upload", bodyFile: tmp, boundary: boundary, as: BookUploadEnvelope.self)
                    // 上传已在服务端落盘：无论中途是否打开该书，都必须完成队列消项与 ID 重写，绝不留队列导致重复上传。
                    let uploaded = out.book
                    let ext = uploaded.localExt
                    let localStore = books.local
                    try await Task.detached(priority: .utility) {
                        let copyTmp = FileManager.default.temporaryDirectory.appendingPathComponent("reinstall-\(UUID().uuidString).\(ext)")
                        defer { try? FileManager.default.removeItem(at: copyTmp) }
                        try FileManager.default.copyItem(at: srcURL, to: copyTmp)
                        _ = try localStore.install(tempFile: copyTmp, bookId: uploaded.id, ext: ext)
                        if ext == "txt" {
                            _ = try? localStore.ensureVirtualEPUBForLocalTXT(
                                bookId: uploaded.id,
                                title: uploaded.displayTitle,
                                authors: uploaded.authors,
                                language: uploaded.language
                            )
                        }
                    }.value
                    books.local.transferProgress(from: localBookId, to: uploaded.id)
                    let oldKey = Self.bookReadingCacheKey(localBookId)
                    let key = Self.bookReadingCacheKey(uploaded.id)
                    if let raw = snapshotCache.loadData(for: oldKey), snapshotCache.loadData(for: key) == nil {
                        snapshotCache.save(raw, for: key)
                    }
                    books.outbox.finishImport(opId: opId, localId: localBookId, serverId: uploaded.id)
                    // 重新放开曾因负 ID 延后的同书操作，让本轮循环立刻接着把划线/书签推上去。
                    deferredOpIDs.removeAll()
                    if books.activeReader?.id != localBookId {
                        books.local.deleteLocal(bookId: localBookId, ext: ext)
                        snapshotCache.remove(for: oldKey)
                    }
                    books.library.removeAll { $0.id == localBookId || $0.id == uploaded.id }
                    books.library.insert(uploaded, at: 0)
                    books.applyPending(books.local.pendingProgress())
                    saveBookLibrarySnapshot()
                    books.localTick &+= 1
                }
            } catch {
                handleAuthErrorIfNeeded(error)
                // 不可重试的客户端 4xx 毒丸移出队列避免永久队头阻塞；鉴权/限流/5xx/断网保留待重试。
                if case let LifeFailure.http(code, _) = error,
                   (400..<500).contains(code),
                   ![401, 408, 425, 429].contains(code) {
                    books.outbox.remove(opId: op.id)
                    continue
                } else {
                    break
                }
            }
        }
    }

    // MARK: - 书架元数据、自定义封面、跨书笔记与统计

    func updateBookMetadata(
        bookId: Int,
        title: String? = nil,
        authors: String? = nil,
        readingStatus: String? = nil,
        shelfTags: [String]? = nil
    ) async -> Bool {
        if let idx = books.library.firstIndex(where: { $0.id == bookId }) {
            if let title { books.library[idx].title = title }
            if let authors { books.library[idx].authors = authors }
            if let readingStatus { books.library[idx].readingStatus = readingStatus }
            if let shelfTags { books.library[idx].shelfTags = shelfTags }
            saveBookLibrarySnapshot()
        }
        guard let client, bookId > 0 else {
            enqueueOutbox(.updateMetadata(opId: UUID().uuidString, bookId: bookId, title: title, authors: authors, readingStatus: readingStatus, shelfTags: shelfTags))
            return true
        }
        var body: [String: Any] = [:]
        if let title { body["title"] = title }
        if let authors { body["authors"] = authors }
        if let readingStatus { body["reading_status"] = readingStatus }
        if let shelfTags { body["shelf_tags"] = shelfTags }
        do {
            let out = try await client.patch("api/books/\(bookId)", json: body, as: BookUpdateEnvelope.self, owner: true)
            if let idx = books.library.firstIndex(where: { $0.id == bookId }) {
                var merged = out.book
                merged.reading = books.library[idx].reading
                books.library[idx] = merged
                saveBookLibrarySnapshot()
            }
            BookSpotlightIndexer.index(books: books.library, localStore: books.local)
            return true
        } catch {
            handleAuthErrorIfNeeded(error)
            if Self.isOfflineNetworkError(error) {
                enqueueOutbox(.updateMetadata(opId: UUID().uuidString, bookId: bookId, title: title, authors: authors, readingStatus: readingStatus, shelfTags: shelfTags))
                return true
            }
            return false
        }
    }

    func uploadBookCover(bookId: Int, jpegData: Data) async -> Bool {
        guard let client, bookId > 0 else { return false }
        do {
            let out = try await client.putBinary("api/books/\(bookId)/cover", data: jpegData, mime: "image/jpeg", as: BookUpdateEnvelope.self, owner: true)
            books.local.saveCover(jpegData, bookId: bookId)
            if let img = ShuxiImage(data: jpegData) {
                books.storeCover(img, id: bookId)
            }
            if let idx = books.library.firstIndex(where: { $0.id == bookId }) {
                var merged = out.book
                merged.reading = books.library[idx].reading
                books.library[idx] = merged
                saveBookLibrarySnapshot()
            }
            books.localTick &+= 1
            BookWidgetSync.sync(book: books.continueBook, localStore: books.local)
            return true
        } catch {
            showNotice("封面没换上：\(error.localizedDescription)")
            return false
        }
    }

    func fetchAllBookNotes(query: String = "", bookId: Int? = nil, color: String = "") async -> [BookGlobalNote]? {
        guard let client else { return nil }
        var parts = ["limit=300"]
        let q = query.trimmingCharacters(in: .whitespacesAndNewlines)
        if !q.isEmpty, let enc = q.addingPercentEncoding(withAllowedCharacters: .urlQueryAllowed) {
            parts.append("q=\(enc)")
        }
        if let bookId, bookId > 0 { parts.append("book_id=\(bookId)") }
        if !color.isEmpty { parts.append("color=\(color)") }
        do {
            let out = try await client.get("api/books/notes?\(parts.joined(separator: "&"))", as: BookGlobalNotesEnvelope.self, owner: true)
            return out.notes
        } catch {
            handleAuthErrorIfNeeded(error)
            return nil
        }
    }

    /// 离线兜底：把本机各书快照里的划线汇总成全局笔记列表，断网时也能检索、编辑并回跳原文。
    func cachedGlobalNotes(query: String = "", bookId: Int? = nil, color: String = "") -> [BookGlobalNote] {
        let q = query.trimmingCharacters(in: .whitespacesAndNewlines)
        let targetColor = color.isEmpty ? "" : BookHighlight.normalizedColor(color)
        var list: [BookGlobalNote] = []
        for book in books.library {
            if let bookId, bookId > 0, book.id != bookId { continue }
            guard let env = snapshotCache.load(BookReadingEnvelope.self, for: Self.bookReadingCacheKey(book.id)) else { continue }
            for h in env.highlights {
                if !targetColor.isEmpty, BookHighlight.normalizedColor(h.color) != targetColor { continue }
                if !q.isEmpty,
                   !h.quote.localizedCaseInsensitiveContains(q),
                   !h.note.localizedCaseInsensitiveContains(q),
                   !book.displayTitle.localizedCaseInsensitiveContains(q) {
                    continue
                }
                list.append(BookGlobalNote(
                    id: h.id,
                    bookId: book.id,
                    bookTitle: book.displayTitle,
                    bookAuthors: book.authors,
                    cfi: h.cfi,
                    quote: h.quote,
                    note: h.note,
                    chapterTitle: h.chapterTitle,
                    color: h.color,
                    createdAt: h.createdAt,
                    updatedAt: h.updatedAt
                ))
            }
        }
        return list.sorted { ($0.updatedAt ?? $0.createdAt ?? "") > ($1.updatedAt ?? $1.createdAt ?? "") }
    }

    func fetchAllBookNotesMarkdown(query: String = "", bookId: Int? = nil) async -> String? {
        guard let client else { return nil }
        var parts = ["format=markdown", "limit=500"]
        let q = query.trimmingCharacters(in: .whitespacesAndNewlines)
        if !q.isEmpty, let enc = q.addingPercentEncoding(withAllowedCharacters: .urlQueryAllowed) {
            parts.append("q=\(enc)")
        }
        if let bookId, bookId > 0 { parts.append("book_id=\(bookId)") }
        guard let data = try? await client.getData("api/books/notes?\(parts.joined(separator: "&"))", owner: true) else { return nil }
        return String(data: data, encoding: .utf8)
    }

    func fetchBookReadingStats(days: Int = 30) async -> BookReadingStats? {
        guard let client else { return nil }
        do {
            return try await client.get("api/books/stats?days=\(days)", as: BookReadingStats.self, owner: true)
        } catch {
            handleAuthErrorIfNeeded(error)
            return nil
        }
    }
}
