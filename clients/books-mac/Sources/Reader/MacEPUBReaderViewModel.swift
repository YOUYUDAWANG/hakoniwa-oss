import Foundation
import SwiftUI
import AppKit

@Observable
@MainActor
final class MacEPUBReaderViewModel {
    let book: LibraryBook
    let controller: MacFoliateReaderController

    var fileURL: URL?
    var reading = BookReadingEnvelope(book: nil, state: BookReadingState(), highlights: [], bookmarks: [])
    var prefs = BookPrefs()
    var toc: [ReaderTocEntry] = []
    var highlights: [BookHighlight] = []
    var bookmarks: [BookBookmark] = []

    var loading = true
    var opening = false
    var bridgeReady = false
    var prepared = false
    var opened = false
    var failure: String?
    var notice: String?
    var chrome = true
    var vertical = false
    var bookHasVertical = false
    var canGoBack = false

    var isJapaneseBook: Bool {
        let lang = book.language.lowercased()
        return lang.hasPrefix("ja") || lang.contains("jp") || bookHasVertical || vertical
    }

    func previewChapterTitle(for targetFraction: Double) -> String {
        let clamped = min(max(targetFraction, 0), 1)
        guard toc.count > 1 else { return currentChapterTitle }
        if abs(clamped - currentFraction) < 0.015, !currentChapterTitle.isEmpty { return currentChapterTitle }
        let idx = min(toc.count - 1, max(0, Int((clamped * Double(toc.count)).rounded(.down))))
        let label = toc[idx].label
        return label.isEmpty ? currentChapterTitle : label
    }

    func scrubToFraction(_ fraction: Double, life: ShuxiModel) {
        let clamped = min(max(fraction, 0), 1)
        hasUserNavigated = true
        noteUserActivity()
        controller.goToFraction(clamped)
        reportCurrent(life: life)
    }

    var currentCFI = ""
    var currentFraction: Double = 0
    var currentChapterTitle = ""
    var currentChapterIndex: Int? = nil
    var pageLabel = ""
    var bookmarkLocation = ReaderBookmarkLocation()

    var selection: ReaderSelection?
    var lookupEntry: BookLookupEntry?
    var lookupLoading = false
    var lookupContext: ReaderWordTap?
    var lookupSourceLabel = ""
    var lookupUnavailableReason: String?
    var lookupQuerySurface = ""
    var footnote: String?
    var editingHighlight: BookHighlight?
    var coReadingQuestion: MacReadingQuestion?
    var explainTarget: MacPassageExplainTarget?
    var systemDictionaryDefinition: String?
    var spoilerMode = "protect"
    var imageDataURL: String?

    var showingTOC = false
    var showingBookmarks = false
    var showingSettings = false
    var searchText = ""
    var searchActive = false
    var searchHits: [ReaderSearchHit] = []
    var activeSearchHitIndex: Int? = nil
    var searching = false
    var searchDone = false
    var twoColumn: Bool = UserDefaults.standard.object(forKey: "example.com.epub.twoColumn") as? Bool ?? true

    var remoteCandidate: BookReadingState?
    var remoteDismissed = false
    var remoteSettled = false
    var hasUserNavigated = false
    private var userModifiedPrefs = false

    private var bootstrapped = false
    private var bootstrapTask: Task<Void, Never>?
    private var openTask: Task<Void, Never>?
    private var remoteTask: Task<Void, Never>?
    private var progressTask: Task<Void, Never>?
    private var lookupTask: Task<Void, Never>?
    private var enhancementTask: Task<Void, Never>?
    private var lastEnhancedChapter: Int?
    private var noticeTask: Task<Void, Never>?
    private var searchVersion = 0
    private var lookupVersion = 0
    /// 五分钟无翻页或交互即截断阅读计时（对齐 iOS `BookReaderSession.idleCutoff`）。
    static let idleCutoff: TimeInterval = 5 * 60

    private var lastAccountedAt = Date()
    private var lastInteractionAt = Date()
    private(set) var isSessionPaused = false
    private var preOpenRelocate: (cfi: String, fraction: Double, chapterTitle: String, pageLabel: String)?
    private var finished = false

    init(book: LibraryBook, localStore: BookLocalStore = .shared, fontStore: BookCustomFontStore? = nil) {
        self.book = book
        self.controller = MacFoliateReaderController(store: localStore, fontStore: fontStore)
        controller.onEvent = { [weak self] event in
            self?.handle(event)
        }
        controller.onUserTurn = { [weak self] in
            self?.hasUserNavigated = true
            self?.noteUserActivity()
        }
    }

    func noteUserActivity(at now: Date = Date()) {
        lastInteractionAt = now
    }

    func pauseReadingClock(life: ShuxiModel, at now: Date = Date()) {
        guard !isSessionPaused else { return }
        if opened {
            reportCurrent(life: life, force: true, now: now)
        }
        isSessionPaused = true
    }

    func resumeReadingClock(at now: Date = Date()) {
        isSessionPaused = false
        lastAccountedAt = now
        lastInteractionAt = now
    }

    func accountableSeconds(now: Date = Date()) -> TimeInterval {
        guard !isSessionPaused else { return 0 }
        let activeEnd = min(now, lastInteractionAt.addingTimeInterval(Self.idleCutoff))
        let raw = activeEnd.timeIntervalSince(lastAccountedAt)
        return min(Self.idleCutoff, max(0, raw))
    }

    func showTransientNotice(_ text: String) {
        notice = text
        noticeTask?.cancel()
        noticeTask = Task { @MainActor [weak self] in
            try? await Task.sleep(for: .seconds(2.8))
            // 关书之后回执也要自己退场：finished 已经置真，
            // 用 !finished 当条件的话这条提示会一直留在阅读器上。
            guard let self, !Task.isCancelled else { return }
            self.notice = nil
        }
    }

    func bootstrap(life: ShuxiModel) {
        guard !bootstrapped, !finished else { return }
        bootstrapped = true
        loading = true
        failure = nil
        bootstrapTask?.cancel()
        bootstrapTask = Task { [weak self] in
            guard let self else { return }
            do {
                let local = life.localBookReading(book)
                self.reading = local
                var initialPrefs = local.state.prefs
                if !local.state.hasPosition && local.state.lastReadAt == nil && ShuxiReadingDefaults.hasUserConfigured {
                    ShuxiReadingDefaults.applyToNewBook(&initialPrefs)
                }
                if UserDefaults.standard.string(forKey: "example.com.epub.tapLookup") == nil {
                    initialPrefs.tapLookup = .double
                }
                self.prefs = initialPrefs
                self.spoilerMode = ShuxiReadingDefaults.spoilerMode
                self.highlights = local.highlights
                self.bookmarks = local.bookmarks
                let url = try await life.ensureBookLocal(book)
                guard !self.finished, !Task.isCancelled else { return }
                self.fileURL = url
                self.prepared = true
                self.loading = false
                self.openIfReady(life: life)
                self.remoteTask?.cancel()
                self.remoteTask = Task { [weak self] in
                    await self?.refreshRemote(life: life)
                }
                if self.book.id > 0 && (self.prefs.furiganaMode != .off || self.prefs.aidMode != .off) {
                    Task { [weak self] in
                        guard let self else { return }
                        await life.fetchBookEnhancementBundle(
                            bookId: self.book.id,
                            furiganaMode: self.prefs.furiganaMode.rawValue,
                            aidMode: self.prefs.aidMode.rawValue
                        )
                    }
                }
                self.startProgressLoop(life: life)
            } catch {
                guard !self.finished, !Task.isCancelled else { return }
                self.loading = false
                self.failure = error.localizedDescription
                self.bootstrapped = false
            }
        }
    }

    private func refreshRemote(life: ShuxiModel) async {
        let before = reading.state
        guard !finished, !Task.isCancelled else { return }
        guard book.id > 0, let fresh = await life.remoteBookReading(book) else {
            if !finished { remoteSettled = true }
            return
        }
        guard !finished, !Task.isCancelled else { return }
        reading.state = fresh.state
        if !userModifiedPrefs {
            var nextPrefs = fresh.state.prefs
            if UserDefaults.standard.string(forKey: "example.com.epub.tapLookup") == nil {
                nextPrefs.tapLookup = .double
            }
            prefs = nextPrefs
        }
        // 打开后迟到的远端划线不静默覆盖本地新增；合并并保留本地未同步的负 ID 划线。
        let known = Set(highlights.map(\.id))
        let localOnly = highlights.filter { $0.id < 0 }
        let additions = fresh.highlights.filter { !known.contains($0.id) }
        highlights = localOnly + fresh.highlights
        let localOnlyMarks = bookmarks.filter { $0.id < 0 }
        bookmarks = localOnlyMarks + fresh.bookmarks
        if opened {
            if !userModifiedPrefs { controller.setPrefs(prefs) }
            controller.setBookmarks(bookmarks)
            for h in additions { controller.addHighlight(h) }
        }
        let localDate = BookReadingState.readDate(before.lastReadAt)
        let remoteDate = BookReadingState.readDate(fresh.state.lastReadAt)
        let sameSpot = before.cfi == fresh.state.cfi && abs(before.fraction - fresh.state.fraction) < 0.002
        if remoteDate.timeIntervalSince(localDate) > 2, !sameSpot, fresh.state.hasPosition {
            remoteCandidate = fresh.state
            // 同时记进共享状态：服务端退回本机位置时也是从那里冒出同一个横幅，
            // 两条路都要能跳过去、留在这里，才不会各说各话。
            life.books.pendingConflict = (bookId: book.id, remote: fresh.state)
        }
        remoteSettled = true
    }

    private func openIfReady(life: ShuxiModel) {
        guard !finished, prepared, bridgeReady, !opened, !opening, fileURL != nil else { return }
        opening = true
        preOpenRelocate = nil
        openTask?.cancel()
        openTask = Task { [weak self] in
            guard let self else { return }
            do {
                let state = self.reading.state
                let jumpCFI = life.consumePendingJump(for: self.book.id)
                let initialCFI = (jumpCFI?.isEmpty == false) ? jumpCFI! : state.cfi
                let initialChapter = (jumpCFI?.isEmpty == false) ? BookReadingState.epubSpineIndex(fromCFI: jumpCFI) : state.currentChapterIndex
                let bookURL = BookSchemeHandler.bookURL(bookId: self.book.id, ext: self.book.readerExt)
                let result = try await self.controller.open(
                    url: bookURL,
                    cfi: initialCFI,
                    chapterIndex: initialChapter,
                    fraction: (jumpCFI?.isEmpty == false) ? 0 : state.fraction,
                    prefs: self.prefs,
                    highlights: self.highlights,
                    bookmarks: self.bookmarks,
                    language: self.book.language,
                    bookId: self.book.id
                )
                guard !self.finished, !Task.isCancelled else { return }
                if let rawToc = result["toc"] as? [[String: Any]] {
                    self.toc = rawToc.enumerated().map { idx, item in
                        ReaderTocEntry(
                            id: idx,
                            label: (item["label"] as? String) ?? "（无题）",
                            href: (item["href"] as? String) ?? "",
                            depth: (item["depth"] as? NSNumber)?.intValue ?? 0
                        )
                    }
                }
                self.controller.setInsets(top: 0, bottom: 0, chromeTop: 6, chromeBottom: 18)
                self.controller.setMaxColumns(self.twoColumn ? 2 : 1)
                if state.hasPosition {
                    self.currentCFI = state.cfi
                    self.currentFraction = state.fraction
                    self.currentChapterTitle = state.chapterTitle
                    self.currentChapterIndex = state.currentChapterIndex
                    if let rel = self.preOpenRelocate {
                        self.pageLabel = rel.pageLabel
                        if self.currentChapterTitle.isEmpty { self.currentChapterTitle = rel.chapterTitle }
                    }
                } else if let rel = self.preOpenRelocate {
                    self.currentCFI = rel.cfi
                    self.currentFraction = rel.fraction
                    self.currentChapterTitle = rel.chapterTitle
                    self.pageLabel = rel.pageLabel
                }
                let now = Date()
                self.lastAccountedAt = now
                self.lastInteractionAt = now
                self.isSessionPaused = false
                self.opened = true
                self.opening = false
            } catch {
                guard !self.finished, !Task.isCancelled else { return }
                self.opening = false
                self.failure = MacReaderErrorText.describe(error)
            }
        }
    }

    private func startProgressLoop(life: ShuxiModel) {
        progressTask?.cancel()
        progressTask = Task { [weak self] in
            while !Task.isCancelled {
                try? await Task.sleep(for: .seconds(15))
                guard let self, !Task.isCancelled, !self.finished else { return }
                self.reportCurrent(life: life)
            }
        }
    }

    func finish(life: ShuxiModel) {
        guard !finished else { return }
        finished = true
        bootstrapTask?.cancel()
        progressTask?.cancel()
        remoteTask?.cancel()
        openTask?.cancel()
        lookupTask?.cancel()
        noticeTask?.cancel()
        // 关书前最后一条进度必须真报上去，不能只留在离线队列里等下次开书。
        // 先排进待报队列，再等补传跑完才收掉阅读器：退出应用时进程说停就停，
        // 先 close 再补传会让 WebView 的脚本调用连着一起被丢掉。
        reportCurrent(life: life, force: true)
        Task { @MainActor [weak self] in
            let bookID = self?.book.id ?? 0
            // 上报时已经起过一个补传任务，这里要等它跑完；
            // 直接再调一次会撞上「同一时刻只允许一次补传」而空跑，最后一条就留在队列里了。
            await life.waitForBookProgressFlush(bookID)
            await life.flushPendingBookProgress(only: bookID)
            self?.controller.close()
        }
    }

    func retryOpen(life: ShuxiModel) {
        guard !opening, !finished else { return }
        openTask?.cancel()
        failure = nil
        opened = false
        bridgeReady = false
        controller.webView?.load(URLRequest(url: BookSchemeHandler.bridgeURL))
        if !prepared {
            bootstrapped = false
            prepared = false
            bootstrap(life: life)
        }
    }

    /// 本地书文件损坏时清掉坏副本重新下载，不污染书架与后续正常打开其他书。
    func redownloadBook(life: ShuxiModel) {
        guard !opening, !finished else { return }
        openTask?.cancel()
        bootstrapTask?.cancel()
        life.books.local.deleteLocal(bookId: book.id, ext: book.readerExt)
        fileURL = nil
        failure = nil
        opened = false
        prepared = false
        bootstrapped = false
        bridgeReady = false
        controller.webView?.load(URLRequest(url: BookSchemeHandler.bridgeURL))
        bootstrap(life: life)
    }

    private var canWritePosition: Bool {
        // 远端尚未落定且用户未翻页前，绝不把初次排版的默认位置覆盖上去；
        // 但一旦用户真实翻页或跳转（hasUserNavigated），即便弱网/关书/⌘Q 时远端未返回，也必须落盘进离线待传队列。
        opened && (hasUserNavigated || (remoteSettled && (remoteCandidate == nil || remoteDismissed)))
    }

    func reportCurrent(life: ShuxiModel, force: Bool = false, now: Date = Date()) {
        guard opened, book.id != 0, canWritePosition else { return }
        let elapsed = accountableSeconds(now: now)
        if !force && elapsed < 1 && currentCFI.isEmpty { return }
        lastAccountedAt = now
        let progress = PendingBookProgress(
            bookId: book.id,
            cfi: currentCFI,
            fraction: currentFraction,
            chapterTitle: currentChapterTitle,
            chapterIndex: currentChapterIndex,
            pendingSeconds: elapsed,
            prefs: prefs,
            updatedAt: now,
            client: "mac"
        )
        _ = life.reportBookProgress(progress)
    }

    func handle(_ event: ReaderEvent) {
        guard !finished else { return }
        switch event {
        case .bridgeReady:
            bridgeReady = true
        case let .relocate(cfi, fraction, chapterTitle, pageLabel, _, selecting):
            if !opened {
                // 初次排版未落定前不覆写已有位置，避免首页事件顶掉真实进度。
                preOpenRelocate = (cfi, fraction, chapterTitle, pageLabel)
                return
            }
            noteUserActivity()
            currentCFI = cfi
            currentFraction = fraction
            currentChapterTitle = chapterTitle
            if let idx = BookReadingState.epubSpineIndex(fromCFI: cfi) {
                currentChapterIndex = idx
            }
            self.pageLabel = pageLabel
            if selecting { chrome = false }
        case let .section(isVertical):
            vertical = isVertical
            if isVertical { bookHasVertical = true }
        case let .tap(center):
            noteUserActivity()
            if center {
                withAnimation(.easeOut(duration: 0.15)) { chrome.toggle() }
            }
        case let .edgeTap(left):
            hasUserNavigated = true
            noteUserActivity()
            controller.triggerEdge(left: left, prefs: prefs)
        case let .turned(moved):
            if moved {
                hasUserNavigated = true
                noteUserActivity()
            }
        case let .history(canBack):
            canGoBack = canBack
        case let .bookmarkLocation(loc):
            guard opened else { return }
            bookmarkLocation = loc
        case let .searchResults(requestID, hits, done, failed):
            guard requestID == searchVersion else { return }
            searchHits = hits
            searching = !done && !failed
            searchDone = done || failed
        case let .layoutError(message):
            failure = message
        case let .selection(sel):
            selection = sel
            lookupEntry = nil
            lookupUnavailableReason = nil
        case .selectionCleared:
            selection = nil
        case .selectionState:
            break
        case let .highlightTap(cfi):
            editingHighlight = highlights.first { $0.cfi == cfi }
        case let .cueTap(cue):
            lookupUnavailableReason = nil
            lookupQuerySurface = cue.surface
            lookupSourceLabel = "助读提示"
            lookupEntry = BookLookupEntry(
                targetKind: "grammar",
                targetKey: cue.patternKey,
                lang: book.language.isEmpty ? "ja" : book.language,
                surface: cue.surface,
                l1: cue.l1, l2: cue.l2, l3: cue.l3, l4: cue.l4
            )
        case let .wordTap(hit):
            lookupContext = hit
            lookupUnavailableReason = nil
            lookupEntry = nil
        case let .imageTap(dataURL):
            imageDataURL = dataURL
        case let .footnote(text):
            footnote = text
        case let .chapterContext(index, _):
            guard opened else { return }
            currentChapterIndex = index
        case let .externalLink(href):
            if let url = URL(string: href), ["http", "https"].contains(url.scheme) {
                NSWorkspace.shared.open(url)
            }
        case let .error(message):
            failure = message
        }
    }

    func focusReader() {
        guard let webView = controller.webView else { return }
        DispatchQueue.main.async { [weak webView] in
            guard let webView, let window = webView.window else { return }
            window.makeFirstResponder(webView)
        }
    }

    func bridgeBecameReady(life: ShuxiModel) {
        openIfReady(life: life)
    }

    func turn(left: Bool, life: ShuxiModel) {
        hasUserNavigated = true
        reportCurrent(life: life)
        controller.turnKey(left: left, prefs: prefs)
    }

    func goToTOC(_ entry: ReaderTocEntry, life: ShuxiModel) {
        guard !entry.href.isEmpty else { return }
        hasUserNavigated = true
        reportCurrent(life: life)
        controller.goTo(entry.href)
        showingTOC = false
    }

    func goToHit(_ hit: ReaderSearchHit, life: ShuxiModel) {
        hasUserNavigated = true
        if let idx = searchHits.firstIndex(where: { $0.id == hit.id }) {
            activeSearchHitIndex = idx
        }
        reportCurrent(life: life)
        controller.goTo(hit.cfi, searchHit: true)
    }

    func stepSearchHit(delta: Int, life: ShuxiModel) {
        guard !searchHits.isEmpty else { return }
        let cur = activeSearchHitIndex ?? (delta > 0 ? -1 : 0)
        let next = (cur + delta + searchHits.count) % searchHits.count
        activeSearchHitIndex = next
        goToHit(searchHits[next], life: life)
    }

    func setTwoColumn(_ enabled: Bool) {
        twoColumn = enabled
        UserDefaults.standard.set(enabled, forKey: "example.com.epub.twoColumn")
        controller.setMaxColumns(enabled ? 2 : 1)
    }

    func setFlow(_ flow: BookPrefs.Flow, life: ShuxiModel) {
        userModifiedPrefs = true
        prefs.flow = flow
        controller.setPrefs(prefs)
        reportCurrent(life: life)
    }

    func setLetterSpacing(_ spacing: BookPrefs.SpacingScale, life: ShuxiModel) {
        userModifiedPrefs = true
        prefs.letterSpacing = spacing
        controller.setPrefs(prefs)
        reportCurrent(life: life, force: true)
    }

    func setParaSpacing(_ spacing: BookPrefs.SpacingScale, life: ShuxiModel) {
        userModifiedPrefs = true
        prefs.paraSpacing = spacing
        controller.setPrefs(prefs)
        reportCurrent(life: life, force: true)
    }

    func markLookupWordKnown(life: ShuxiModel) {
        let surface = lookupEntry?.surface.isEmpty == false ? lookupEntry!.surface : lookupQuerySurface
        guard !surface.isEmpty else { return }
        controller.stripFurigana(surface)
        let ent = lookupEntry
        let targetKey = ent?.targetKey.isEmpty == false ? ent!.targetKey : surface
        let reading = ent?.reading ?? ""
        let ch = currentChapterIndex ?? 0
        dismissLookup()
        showTransientNotice("已记住「\(surface)」读音，本页注音已收起")
        Task {
            _ = await life.sendBookCognitionFeedback(
                kind: "known_reading",
                lang: ent?.lang ?? "ja",
                targetKind: "lexicon",
                targetKey: targetKey,
                bookId: book.id,
                chapter: ch,
                quote: surface,
                detail: "",
                reading: reading
            )
        }
    }

    func deleteBookmark(_ mark: BookBookmark, life: ShuxiModel) {
        guard !finished else { return }
        let previous = bookmarks
        bookmarks.removeAll { $0.id == mark.id }
        controller.setBookmarks(bookmarks)
        Task { @MainActor [weak self] in
            guard let self else { return }
            do {
                try await life.deleteBookBookmark(bookId: self.book.id, bookmarkId: mark.id)
                guard !self.finished else { return }
                self.showTransientNotice("已取消书签")
            } catch {
                guard !self.finished else { return }
                self.bookmarks = previous
                self.controller.setBookmarks(previous)
                self.showTransientNotice("取消书签失败：\(error.localizedDescription)")
            }
        }
    }

    func goBack() {
        guard canGoBack else { return }
        hasUserNavigated = true
        controller.back()
    }

    func jumpToRemote(life: ShuxiModel) {
        let pendingMatch: BookReadingState? = {
            if let conflict = life.books.pendingConflict, conflict.bookId == book.id {
                return conflict.remote
            }
            return nil
        }()
        guard let remote = pendingMatch ?? remoteCandidate else { return }
        remoteDismissed = true
        remoteCandidate = nil
        hasUserNavigated = true
        // 本机不再有自己的位置要守：把被退回的那条待报一起清掉，并把服务端位置记成新基线，
        // 否则下次补传还会拿旧位置再撞一次冲突。
        life.acceptRemoteBookProgress(bookId: book.id, remoteCfi: remote.cfi)
        if !remote.cfi.isEmpty {
            controller.goTo(remote.cfi)
        } else {
            controller.goToFraction(remote.fraction)
        }
    }

    /// 用户选「留在这里」：本机位置带 force_position 覆盖另一端，阅读时长一起报上去。
    func stayHere(life: ShuxiModel) {
        remoteDismissed = true
        remoteCandidate = nil
        hasUserNavigated = true
        guard opened, book.id > 0 else { return }
        let now = Date()
        let elapsed = min(600, max(0, now.timeIntervalSince(lastAccountedAt)))
        lastAccountedAt = now
        let progress = PendingBookProgress(
            bookId: book.id,
            cfi: currentCFI,
            fraction: currentFraction,
            chapterTitle: currentChapterTitle,
            chapterIndex: currentChapterIndex,
            pendingSeconds: elapsed,
            prefs: prefs,
            updatedAt: now,
            client: "mac"
        )
        Task { @MainActor [weak self] in
            let ok = await life.forceSyncBookProgress(progress)
            guard let self, ok else { return }
            self.showTransientNotice("已把这台 Mac 的位置同步上去")
        }
    }

    func performSearch() {
        let q = searchText.trimmingCharacters(in: .whitespacesAndNewlines)
        guard opened, !q.isEmpty else {
            searchHits = []
            searching = false
            controller.clearSearch()
            return
        }
        searchVersion += 1
        searchHits = []
        searching = true
        searchDone = false
        controller.search(q, requestID: searchVersion)
    }

    func stopSearch() {
        searchText = ""
        searchHits = []
        searching = false
        searchActive = false
        controller.clearSearch()
    }

    func dismissLookup() {
        lookupVersion += 1
        lookupTask?.cancel()
        lookupLoading = false
        lookupEntry = nil
        lookupContext = nil
        lookupUnavailableReason = nil
        lookupSourceLabel = ""
        lookupQuerySurface = ""
        systemDictionaryDefinition = nil
    }

    @discardableResult
    func dismissTopOverlay() -> Bool {
        if imageDataURL != nil { imageDataURL = nil; return true }
        if footnote != nil { footnote = nil; return true }
        if lookupLoading || lookupEntry != nil || lookupUnavailableReason != nil {
            dismissLookup()
            return true
        }
        if selection != nil {
            selection = nil
            controller.deselect()
            return true
        }
        if searchActive {
            stopSearch()
            return true
        }
        if showingTOC || showingBookmarks {
            showingTOC = false
            showingBookmarks = false
            return true
        }
        if showingSettings {
            showingSettings = false
            return true
        }
        return false
    }

    func setFont(_ delta: Int, life: ShuxiModel) {
        userModifiedPrefs = true
        prefs.font = min(BookPrefs.fontRange.upperBound, max(BookPrefs.fontRange.lowerBound, prefs.font + delta))
        controller.setPrefs(prefs)
        reportCurrent(life: life, force: true)
    }

    func resetFont(life: ShuxiModel) {
        userModifiedPrefs = true
        prefs.font = 100
        controller.setPrefs(prefs)
        reportCurrent(life: life, force: true)
    }

    func setMargin(_ margin: BookPrefs.Margin, life: ShuxiModel) {
        userModifiedPrefs = true
        prefs.margin = margin
        controller.setPrefs(prefs)
        reportCurrent(life: life, force: true)
    }

    func setLineHeight(_ lh: Double, life: ShuxiModel) {
        userModifiedPrefs = true
        prefs.lineHeight = lh
        controller.setPrefs(prefs)
        reportCurrent(life: life, force: true)
    }

    func setFace(_ face: BookPrefs.Face, life: ShuxiModel) {
        userModifiedPrefs = true
        prefs.face = face
        controller.setPrefs(prefs)
        reportCurrent(life: life, force: true)
    }

    func setCustomFont(_ fileName: String, life: ShuxiModel) {
        userModifiedPrefs = true
        prefs.customFont = fileName
        controller.setPrefs(prefs)
        reportCurrent(life: life, force: true)
    }

    func setTheme(_ theme: BookPrefs.Theme, life: ShuxiModel) {
        userModifiedPrefs = true
        prefs.theme = theme
        controller.setPrefs(prefs)
        reportCurrent(life: life, force: true)
    }

    func setWritingMode(_ mode: BookPrefs.WritingMode, life: ShuxiModel) {
        userModifiedPrefs = true
        prefs.writingMode = mode
        controller.setPrefs(prefs)
        reportCurrent(life: life, force: true)
    }

    func setTurnMode(_ mode: BookPrefs.TurnMode, life: ShuxiModel) {
        userModifiedPrefs = true
        prefs.turnMode = mode
        controller.setPrefs(prefs)
        reportCurrent(life: life, force: true)
    }

    func setFuriganaMode(_ mode: BookPrefs.FuriganaMode, life: ShuxiModel) {
        userModifiedPrefs = true
        prefs.furiganaMode = mode
        controller.setPrefs(prefs)
        reportCurrent(life: life, force: true)
        lastEnhancedChapter = nil
        if let ch = currentChapterIndex {
            loadChapterEnhancement(chapter: ch, life: life)
        }
    }

    func setFuriganaStyle(_ style: BookPrefs.FuriganaStyle, life: ShuxiModel) {
        userModifiedPrefs = true
        prefs.furiganaStyle = style
        controller.setPrefs(prefs)
        reportCurrent(life: life, force: true)
    }

    func setAidMode(_ mode: BookPrefs.AidMode, life: ShuxiModel) {
        userModifiedPrefs = true
        prefs.aidMode = mode
        controller.setPrefs(prefs)
        reportCurrent(life: life, force: true)
        lastEnhancedChapter = nil
        if let ch = currentChapterIndex {
            loadChapterEnhancement(chapter: ch, life: life)
        }
    }

    func setSpoilerMode(_ mode: String, life: ShuxiModel) {
        let normalized = ["protect", "reread_open", "unlocked"].contains(mode) ? mode : "protect"
        spoilerMode = normalized
        lastEnhancedChapter = nil
        Task { [weak self] in
            guard let self else { return }
            await life.setBookSpoilerMode(bookId: self.book.id, mode: normalized)
            if let ch = self.currentChapterIndex {
                self.loadChapterEnhancement(chapter: ch, life: life)
            }
        }
    }

    func loadChapterEnhancement(chapter: Int, life: ShuxiModel) {
        guard opened, book.id > 0, !finished else { return }
        let aid = prefs.aidMode.rawValue
        let furi = prefs.furiganaMode.rawValue
        let mode = spoilerMode
        guard aid != "off" || furi != "off" else { return }
        if lastEnhancedChapter == chapter { return }
        lastEnhancedChapter = chapter

        if let cached = life.books.local.loadEnhancement(
            bookId: book.id, chapter: chapter, aidMode: aid, furiganaMode: furi, spoilerMode: mode
        ) {
            controller.setEnhancement(cached)
        }

        enhancementTask?.cancel()
        enhancementTask = Task { [weak self] in
            guard let self else { return }
            if let fresh = await life.fetchBookChapterEnhancement(
                bookId: self.book.id,
                chapter: chapter,
                furiganaMode: furi,
                aidMode: aid,
                spoilerMode: mode
            ) {
                guard !self.finished, !Task.isCancelled,
                      self.currentChapterIndex == chapter,
                      self.prefs.aidMode.rawValue == aid,
                      self.prefs.furiganaMode.rawValue == furi else { return }
                if !fresh.spoilerBoundary.spoilerMode.isEmpty {
                    self.spoilerMode = fresh.spoilerBoundary.spoilerMode
                }
                self.controller.setEnhancement(fresh)
            }
        }
    }

    func openExplainForSelection() {
        guard let sel = selection, book.id > 0 else { return }
        let ch = currentChapterIndex ?? BookReadingState.epubSpineIndex(fromCFI: sel.cfi) ?? 0
        explainTarget = MacPassageExplainTarget(
            bookId: book.id,
            bookTitle: book.displayTitle,
            chapterIndex: ch,
            chapterTitle: sel.chapterTitle.isEmpty ? currentChapterTitle : sel.chapterTitle,
            quote: sel.quote,
            sentence: sel.quote,
            paragraph: sel.paragraph
        )
    }

    func toggleBookmark(life: ShuxiModel) {
        let loc = bookmarkLocation
        guard !loc.cfi.isEmpty, !finished else { return }
        Task { [weak self] in
            guard let self else { return }
            do {
                if let id = loc.ids.first {
                    try await life.deleteBookBookmark(bookId: self.book.id, bookmarkId: id)
                    guard !self.finished else { return }
                    self.bookmarks.removeAll { $0.id == id }
                    self.showTransientNotice("已取消书签")
                } else {
                    let mark = try await life.addBookBookmark(
                        bookId: self.book.id,
                        cfi: loc.cfi,
                        fraction: self.currentFraction,
                        chapter: self.currentChapterTitle,
                        excerpt: loc.excerpt
                    )
                    guard !self.finished else { return }
                    self.bookmarks.insert(mark, at: 0)
                    self.showTransientNotice("已添加书签")
                }
                self.controller.setBookmarks(self.bookmarks)
            } catch {
                guard !self.finished else { return }
                self.showTransientNotice(error.localizedDescription)
            }
        }
    }

    func addSelection(color: String, withNote: Bool, life: ShuxiModel) {
        guard let sel = selection, !finished else { return }
        Task { [weak self] in
            guard let self else { return }
            do {
                let h = try await life.addBookHighlight(
                    bookId: self.book.id,
                    cfi: sel.cfi,
                    quote: sel.quote,
                    chapterTitle: sel.chapterTitle,
                    color: color
                )
                guard !self.finished else { return }
                self.highlights.removeAll { $0.id == h.id }
                self.highlights.insert(h, at: 0)
                self.controller.addHighlight(h)
                self.controller.deselect()
                self.selection = nil
                if withNote { self.editingHighlight = h }
            } catch {
                guard !self.finished else { return }
                self.showTransientNotice(error.localizedDescription)
            }
        }
    }

    func deleteHighlight(_ h: BookHighlight, life: ShuxiModel) {
        guard !finished else { return }
        Task { [weak self] in
            guard let self else { return }
            do {
                try await life.deleteBookHighlight(bookId: self.book.id, highlightId: h.id)
                guard !self.finished else { return }
                self.highlights.removeAll { $0.id == h.id }
                self.controller.removeHighlight(cfi: h.cfi)
                self.editingHighlight = nil
            } catch {
                guard !self.finished else { return }
                self.showTransientNotice(error.localizedDescription)
            }
        }
    }

    func saveHighlight(_ h: BookHighlight, note: String, color: String, life: ShuxiModel) {
        guard !finished else { return }
        Task { [weak self] in
            guard let self else { return }
            do {
                let updated = try await life.updateBookHighlight(bookId: self.book.id, highlightId: h.id, note: note, color: color)
                guard !self.finished else { return }
                if let idx = self.highlights.firstIndex(where: { $0.id == h.id }) {
                    self.highlights[idx] = updated
                }
                self.controller.removeHighlight(cfi: updated.cfi)
                self.controller.addHighlight(updated)
                self.editingHighlight = nil
            } catch {
                guard !self.finished else { return }
                self.showTransientNotice(error.localizedDescription)
            }
        }
    }

    func startListening(life: ShuxiModel) {
        let player = life.books.ttsPlayer
        if player.isPlayingBook(book.id) {
            player.togglePlayPause()
            return
        }
        let chapter = currentChapterIndex ?? BookReadingState.epubSpineIndex(fromCFI: currentCFI) ?? 0
        Task { @MainActor [weak self] in
            guard let self else { return }
            let ok = await player.start(book: self.book, chapterIndex: chapter, life: life)
            if !ok {
                self.showTransientNotice(player.statusMessage ?? "当前章节暂时无法起播听读")
            }
        }
    }

    func askXiaoxia(quote rawQuote: String = "") {
        let quote = rawQuote.trimmingCharacters(in: .whitespacesAndNewlines)
        let chapter = currentChapterTitle.isEmpty ? "当前章节" : currentChapterTitle
        let prefill = quote.isEmpty
            ? "我在读《\(book.displayTitle)》「\(chapter)」，想和你聊聊"
            : "我在读《\(book.displayTitle)》「\(chapter)」，读到这一段想和你聊聊：\n「\(String(quote.prefix(240)))」"
        if selection != nil {
            selection = nil
            controller.deselect()
        }
        coReadingQuestion = MacReadingQuestion(
            bookId: book.id,
            bookTitle: book.displayTitle,
            chapter: chapter,
            quote: quote,
            initialPrefill: prefill
        )
    }

    /// 离线优先查词：先 0ms 查本地缓存增强与三语 SQLite 离线词典，未命中再异步请求云端 `/lookup`；
    /// 资源缺失时明确提示，始终不阻塞翻页。
    func lookupSelectionOrWord(
        life: ShuxiModel,
        dictionary: BookOfflineDictionary? = nil
    ) {
        let dictionary = dictionary ?? life.books.dictionary
        guard !finished, lookupContext != nil || selection != nil else { return }
        let hit = lookupContext
        let rawSurface = hit?.surface ?? String((selection?.quote ?? "").prefix(24))
        let surface = rawSurface.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !surface.isEmpty else { return }

        lookupVersion += 1
        let version = lookupVersion
        lookupTask?.cancel()
        lookupQuerySurface = surface
        lookupUnavailableReason = nil
        systemDictionaryDefinition = MacSystemDictionary.lookup(surface)

        let chapter = hit?.chapterIndex ?? currentChapterIndex ?? 0
        let langHint = book.language.isEmpty ? "ja" : String(book.language.prefix(2)).lowercased()

        // 1) 本机离线优先（已下载 SQLite 词典 + 内置日语同形异义警戒 + 章节缓存）
        if let localHit = dictionary.lookup(surface: surface, lang: langHint)
            ?? dictionary.lookupPrefix(in: surface, lang: langHint).entry {
            lookupEntry = localHit
            lookupSourceLabel = dictionary.isInstalled ? "离线词典" : "基础词表"
            lookupLoading = false
            return
        }

        // 2) 在线兜底 / 语境查词（可被下一次查词或关闭取消，绝不阻塞翻页）
        let dictInstalled = dictionary.isInstalled
        guard life.client != nil else {
            lookupLoading = false
            lookupEntry = nil
            lookupSourceLabel = ""
            lookupUnavailableReason = dictInstalled
                ? "当前离线，本机词典未收录「\(surface)」"
                : "当前离线且本机尚未下载离线词典"
            return
        }

        lookupLoading = true
        lookupEntry = nil
        lookupSourceLabel = ""
        lookupTask = Task { [weak self] in
            guard let self else { return }
            let entry = await life.lookupBookWord(
                bookId: self.book.id,
                chapter: chapter,
                surface: surface,
                lang: langHint,
                pIdx: hit?.pIdx ?? self.selection?.pIdx,
                sentence: hit?.sentence ?? "",
                paragraph: hit?.paragraph ?? self.selection?.paragraph ?? ""
            )
            guard !self.finished, !Task.isCancelled, self.lookupVersion == version else { return }
            self.lookupLoading = false
            if let entry {
                self.lookupEntry = entry
                self.lookupSourceLabel = "云端词典"
                self.lookupUnavailableReason = nil
            } else {
                self.lookupEntry = nil
                self.lookupUnavailableReason = dictInstalled
                    ? "没有查到「\(surface)」的释义"
                    : "暂时无法查到「\(surface)」（本机离线词典尚未下载）"
            }
        }
    }
}

enum MacReaderErrorText {
    static func describe(_ error: Error) -> String {
        let ns = error as NSError
        if let msg = ns.userInfo["WKJavaScriptExceptionMessage"] as? String, !msg.isEmpty { return msg }
        return error.localizedDescription
    }
}
