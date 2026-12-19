import AVFoundation
import SwiftUI
import UIKit

/// 阅读器的纸色与墨色：与网页阅读器 `books-core.js` 逐字节对齐。
extension BookPrefs.Theme {
    func resolved(_ scheme: ColorScheme) -> Self { self == .auto ? (scheme == .dark ? .night : .paper) : self }

    var label: String {
        switch self {
        case .auto: "自动"
        case .paper: "暖纸"
        case .sepia: "米黄"
        case .night: "暖黑"
        }
    }
    var paper: Color { Color(uiColor: paperUI) }
    var paperUI: UIColor {
        switch self {
        case .auto, .paper: UIColor(red: 0xF7 / 255, green: 0xF4 / 255, blue: 0xEE / 255, alpha: 1)
        case .sepia: UIColor(red: 0xF2 / 255, green: 0xEA / 255, blue: 0xD6 / 255, alpha: 1)
        case .night: UIColor(red: 0x17 / 255, green: 0x16 / 255, blue: 0x15 / 255, alpha: 1)
        }
    }
    var ink: Color {
        switch self {
        case .auto, .paper: Color(red: 0x23 / 255, green: 0x20 / 255, blue: 0x1C / 255)
        case .sepia: Color(red: 0x3B / 255, green: 0x31 / 255, blue: 0x24 / 255)
        case .night: Color(red: 0xD8 / 255, green: 0xD3 / 255, blue: 0xC8 / 255)
        }
    }
    /// 箱庭暖琥珀强调色（书签丝带、选中环、微进度填充）
    var accent: Color {
        isDark
            ? Color(red: 0xE8 / 255, green: 0xB2 / 255, blue: 0x58 / 255)
            : Color(red: 0xB8 / 255, green: 0x7A / 255, blue: 0x24 / 255)
    }
    var cardSurface: Color {
        switch self {
        case .night: Color.white.opacity(0.065)
        case .sepia: Color(red: 0xE8 / 255, green: 0xDC / 255, blue: 0xC0 / 255).opacity(0.65)
        case .auto, .paper: Color.white.opacity(0.74)
        }
    }
    var hairline: Color {
        ink.opacity(isDark ? 0.14 : 0.09)
    }
    var isDark: Bool { self == .night }
}

extension BookPrefs.Face {
    var label: String {
        switch self {
        case .book: "原书"
        case .mincho: "明朝"
        case .gothic: "黑体"
        }
    }
}

extension BookPrefs.PageTransition {
    var label: String {
        switch self {
        case .slide: "平推"
        case .curl: "卷页"
        case .fade: "淡入"
        }
    }
}

extension BookPrefs.FuriganaStyle {
    var label: String {
        switch self {
        case .blend: "同原书"
        case .subtle: "轻淡"
        }
    }
}

enum BookHighlightPalette {
    static func color(_ name: String) -> Color {
        switch BookHighlight.normalizedColor(name) {
        case "rose": Color(red: 232 / 255, green: 110 / 255, blue: 130 / 255)
        case "mint": Color(red: 90 / 255, green: 196 / 255, blue: 150 / 255)
        case "sky": Color(red: 96 / 255, green: 160 / 255, blue: 230 / 255)
        case "violet": Color(red: 160 / 255, green: 130 / 255, blue: 230 / 255)
        default: Color(red: 232 / 255, green: 170 / 255, blue: 60 / 255)
        }
    }
}

/// 去掉日文/中文单字间多余全角空格（如 `第　一　章` -> `第一章`）。
func normalizeBookChapterTitle(_ raw: String) -> String {
    let trimmed = raw.trimmingCharacters(in: .whitespacesAndNewlines)
    guard !trimmed.isEmpty else { return "" }
    let collapsed = trimmed.replacingOccurrences(of: #"\s+"#, with: " ", options: .regularExpression)
    let cjk = #"[\p{Han}\p{Hiragana}\p{Katakana}〇一二三四五六七八九十百千]"#
    var out = collapsed
    let pattern = "(\(cjk)) (\(cjk))"
    while let range = out.range(of: pattern, options: .regularExpression) {
        let matched = String(out[range])
        out.replaceSubrange(range, with: matched.replacingOccurrences(of: " ", with: ""))
    }
    return out
}

// MARK: - 一次打开的阅读会话

@Observable
@MainActor
final class BookReaderSession {
    enum Phase: Equatable {
        case preparing
        case opening
        case ready
        case failed(String)
    }

    var book: LibraryBook
    var phase: Phase = .preparing
    var toc: [ReaderTocEntry] = []
    var dir = "ltr"
    var vertical = false
    var bookHasVertical = false
    var cfi = ""
    var fraction: Double = 0
    var chapterTitle = ""
    var currentChapterIndex = 0
    var visibleExcerpt = ""
    var spoilerMode = "protect"
    var enhancement: BookChapterEnhancement?
    var pageLabel = ""
    var tocHref = ""
    var prefs = BookPrefs()
    var highlights: [BookHighlight] = []
    var bookmarks: [BookBookmark] = []
    var bookmarkLocation = ReaderBookmarkLocation()
    var bookmarkBusy = false
    var canGoBack = false
    var searchHits: [ReaderSearchHit] = []
    var lastSearchQuery = ""
    var activeSearchHitIndex: Int? = nil
    var searching = false
    var searchFailed = false
    @ObservationIgnored private var searchRequestID = 0
    var selection: ReaderSelection?
    var chromeVisible = true
    var scrubbing = false
    var scrubValue: Double = 0

    @ObservationIgnored let controller = FoliateReaderController()
    @ObservationIgnored private var bridgeReady = false
    @ObservationIgnored private var opened = false
    @ObservationIgnored private var fileURL: URL?
    @ObservationIgnored private var startCFI = ""
    @ObservationIgnored private var startChapterIndex: Int?
    @ObservationIgnored private var pendingSeconds: Double = 0
    @ObservationIgnored private var lastTick = Date()
    @ObservationIgnored private var lastActive = Date()
    @ObservationIgnored private var saveTask: Task<Void, Never>?
    @ObservationIgnored private var refreshTask: Task<Void, Never>?
    @ObservationIgnored private var tickTask: Task<Void, Never>?
    @ObservationIgnored var foreground = true
    @ObservationIgnored var onHighlightTap: ((BookHighlight) -> Void)?
    @ObservationIgnored var onCueTap: ((BookEnhancementCue) -> Void)?
    @ObservationIgnored var onWordTap: ((ReaderWordTap) -> Void)?
    @ObservationIgnored var onImageTap: ((String) -> Void)?
    @ObservationIgnored var onFootnote: ((String) -> Void)?
    @ObservationIgnored var onManualTurn: (() -> Void)?
    @ObservationIgnored var hasActivePeek: (() -> Bool)?
    @ObservationIgnored var onDismissPeek: (() -> Void)?
    @ObservationIgnored weak var life: ShuxiModel?

    /// 五分钟没翻页、没碰：不算在读（与网页端一致）
    static let idleCutoff: TimeInterval = 5 * 60

    let followPlayback: Bool

    init(book: LibraryBook, followPlayback: Bool = false) {
        self.followPlayback = followPlayback
        self.book = book
        controller.onEvent = { [weak self] ev in self?.handle(ev) }
    }

    var percentText: String { "\(Int((min(max(fraction, 0), 1) * 100).rounded()))%" }
    var displayChapter: String { normalizeBookChapterTitle(chapterTitle) }

    // MARK: 打开

    func start(_ life: ShuxiModel) async {
        self.life = life
        phase = .preparing
        if opened {
            opened = false
            bridgeReady = false
            controller.webView?.reload()
        }
        do {
            guard book.openableInReader else { throw BooksFailure.unsupported(book.localExt) }
            let local = life.books.isLocal(book)
            refreshTask?.cancel()
            let fetch = Task { await life.remoteBookReading(book) }
            fileURL = try await life.ensureBookLocal(book)
            let remote = local ? nil : await fetch.value
            let env = remote ?? life.localBookReading(book)
            if let fresh = env.book, book.title.isEmpty || fresh.id == book.id {
                var merged = fresh
                merged.reading = book.reading
                if book.title.isEmpty { book = merged } else { book.title = merged.title.isEmpty ? book.title : merged.title }
            }
            var resolvedPrefs = env.state.prefs
            if !env.state.hasPosition && env.state.lastReadAt == nil && ShuxiReadingDefaults.hasUserConfigured {
                ShuxiReadingDefaults.applyToNewBook(&resolvedPrefs)
            }
            prefs = resolvedPrefs
            spoilerMode = ShuxiReadingDefaults.spoilerMode
            let jumpCFI = life.consumePendingJump(for: book.id)
            if let jumpCFI, !jumpCFI.isEmpty {
                startCFI = jumpCFI
                fraction = 0
                startChapterIndex = BookReadingState.epubSpineIndex(fromCFI: jumpCFI)
            } else {
                startCFI = env.state.cfi
                fraction = env.state.fraction
                startChapterIndex = env.state.currentChapterIndex
                // 只有台本的「看原文」指定朗读位置。书架继续读始终恢复书页。
                if followPlayback && life.books.ttsPlayer.isPlayingBook(book.id) {
                    startChapterIndex = life.books.ttsPlayer.activeChapterIndex
                    let savedChapter = BookReadingState.epubSpineIndex(fromCFI: startCFI) ?? env.state.currentChapterIndex
                    if savedChapter != startChapterIndex {
                        startCFI = ""
                        fraction = 0
                    }
                }
            }
            if let startChapterIndex { currentChapterIndex = startChapterIndex }
            chapterTitle = normalizeBookChapterTitle(env.state.chapterTitle)
            highlights = env.highlights
            bookmarks = env.bookmarks
            phase = .opening
            if local {
                refreshTask = Task { [weak self] in
                    guard let remote = await fetch.value, let self, !Task.isCancelled else { return }
                    let serverIsNewer = BookReadingState.readDate(remote.state.lastReadAt) >= BookReadingState.readDate(env.state.lastReadAt)
                    let serverHasIrodori = remote.state.prefs.ttsModel == "irodori-v5" && prefs.ttsModel != "irodori-v5"
                    if serverHasIrodori || (serverIsNewer && remote.state.prefs != prefs) {
                        var merged = prefs
                        if remote.state.prefs.ttsModel == "irodori-v5" || !remote.state.prefs.ttsVoice.isEmpty {
                            merged.ttsModel = remote.state.prefs.ttsModel
                            merged.ttsVoice = remote.state.prefs.ttsVoice
                            merged.ttsDialogueVoice = remote.state.prefs.ttsDialogueVoice
                            merged.ttsDualVoice = remote.state.prefs.ttsDualVoice
                            merged.ttsMultiVoice = remote.state.prefs.ttsMultiVoice
                            merged.ttsEmotionTags = remote.state.prefs.ttsEmotionTags
                        }
                        prefs = merged
                        life.books.ttsPlayer.refreshPrefsFromSessionIfNeeded(session: self)
                    }
                    let ttsPlayingSameBook = life.books.ttsPlayer.isActive && (life.books.ttsPlayer.activeBook?.id == book.id)
                    let trivialDiff = abs(remote.state.fraction - fraction) < 0.015
                    if !ttsPlayingSameBook, !trivialDiff,
                       !remote.state.cfi.isEmpty, remote.state.cfi != env.state.cfi,
                       remote.state.cfi != cfi, serverIsNewer {
                        life.books.pendingConflict = (book.id, remote.state)
                    }
                    if highlights == env.highlights, bookmarks == env.bookmarks {
                        for old in highlights where !remote.highlights.contains(old) { controller.removeHighlight(cfi: old.cfi) }
                        for h in remote.highlights where !highlights.contains(h) { controller.addHighlight(h) }
                        highlights = remote.highlights
                        bookmarks = remote.bookmarks
                        controller.setBookmarks(bookmarks)
                    }
                }
            }
            await openIfReady()
        } catch {
            phase = .failed(error.localizedDescription)
        }
        tickTask?.cancel()
        tickTask = Task { [weak self] in
            while !Task.isCancelled {
                try? await Task.sleep(for: .seconds(15))
                self?.tick()
            }
        }
    }

    private func openIfReady() async {
        guard bridgeReady, !opened, fileURL != nil, phase == .opening else { return }
        opened = true
        do {
            let info = try await controller.open(
                url: BookSchemeHandler.bookURL(bookId: book.id, ext: book.readerExt),
                cfi: startCFI,
                chapterIndex: startChapterIndex,
                fraction: fraction,
                prefs: prefs, highlights: highlights, bookmarks: bookmarks,
                language: book.language,
                bookId: book.id
            )
            dir = (info["dir"] as? String) ?? "ltr"
            vertical = (info["vertical"] as? Bool) ?? vertical
            if vertical { bookHasVertical = true }
            if book.title.isEmpty, let t = info["title"] as? String { book.title = t }
            let rawToc = (info["toc"] as? [[String: Any]]) ?? []
            toc = rawToc.enumerated().map { i, t in
                ReaderTocEntry(id: i, label: normalizeBookChapterTitle((t["label"] as? String) ?? ""),
                               href: (t["href"] as? String) ?? "",
                               depth: (t["depth"] as? NSNumber)?.intValue ?? 0)
            }
            phase = .ready
            lastTick = Date()
            poke()
        } catch {
            phase = .failed("这本书打不开：\(FoliateReaderController.describeError(error))")
        }
    }

    // MARK: 事件

    private func handle(_ ev: ReaderEvent) {
        switch ev {
        case .bridgeReady:
            bridgeReady = true
            Task { await openIfReady() }
        case let .relocate(cfi, fraction, chapter, page, href, selecting):
            poke()
            if !cfi.isEmpty { self.cfi = cfi }
            self.fraction = fraction
            if !scrubbing { scrubValue = fraction }
            self.chapterTitle = normalizeBookChapterTitle(chapter)
            self.pageLabel = page
            self.tocHref = href
            if selection != nil, !selecting { selection = nil }
            scheduleSave()
        case let .section(v):
            vertical = v
            if v { bookHasVertical = true }
        case let .tap(center):
            poke()
            if selection != nil { controller.deselect(); selection = nil; return }
            if hasActivePeek?() == true { onDismissPeek?(); return }
            if center { setChrome(!chromeVisible) }
        case let .edgeTap(left):
            poke()
            if selection != nil { controller.deselect(); selection = nil; return }
            if hasActivePeek?() == true { onDismissPeek?(); return }
            controller.triggerEdgeTurn(left: left)
        case let .turned(moved):
            poke()
            onDismissPeek?()
            setChrome(false)
            if moved {
                HibiHaptics.selection()
                onManualTurn?()
            }
        case let .history(available):
            canGoBack = available
        case let .bookmarkLocation(location):
            bookmarkLocation = location
        case let .searchResults(id, hits, done, failed):
            guard id == searchRequestID else { return }
            searchHits = hits
            searching = !done
            searchFailed = failed
        case .layoutError:
            phase = .failed("排版没有切换成功，请重新打开")
        case let .selection(sel):
            poke()
            onDismissPeek?()
            selection = sel
        case .selectionCleared:
            selection = nil
        case let .selectionState(active):
            if active { onDismissPeek?() }
        case let .highlightTap(cfi):
            poke()
            onDismissPeek?()
            if let h = highlights.first(where: { $0.cfi == cfi }) { onHighlightTap?(h) }
        case let .cueTap(cue):
            poke()
            onCueTap?(cue)
        case let .wordTap(tap):
            poke()
            setChrome(false)
            onWordTap?(tap)
        case let .imageTap(dataURL):
            poke()
            onDismissPeek?()
            setChrome(false)
            onImageTap?(dataURL)
        case let .footnote(text):
            poke()
            onFootnote?(text)
        case let .chapterContext(idx, excerpt):
            if !excerpt.isEmpty { visibleExcerpt = excerpt }
            let chapterChanged = idx != currentChapterIndex
            if chapterChanged || enhancement == nil {
                currentChapterIndex = idx
                if chapterChanged && phase == .ready { saveNow() }
                Task { await refreshEnhancement(chapter: idx) }
            }
        case let .externalLink(href):
            if let url = URL(string: href), ["http", "https"].contains(url.scheme ?? "") {
                UIApplication.shared.open(url)
            }
        case let .error(msg):
            if phase != .ready { phase = .failed(msg.isEmpty ? "阅读器出错了" : msg) }
        }
    }

    func poke() { lastActive = Date() }

    func setChrome(_ on: Bool) { chromeVisible = on }

    var isRTL: Bool { prefs.turnMode == .book && dir == "rtl" && prefs.writingMode != .horizontal }
    var isJapaneseBook: Bool {
        let lang = (enhancement?.language.isEmpty == false ? enhancement!.language : book.language).lowercased()
        return lang.hasPrefix("ja") || lang.contains("jp") || bookHasVertical || vertical
    }
    var marked: Bool { !bookmarkLocation.ids.isEmpty }

    func previewChapterTitle(for targetFraction: Double) -> String {
        let clamped = min(max(targetFraction, 0), 1)
        guard toc.count > 1 else { return displayChapter }
        if abs(clamped - fraction) < 0.015, !displayChapter.isEmpty { return displayChapter }
        let idx = min(toc.count - 1, max(0, Int((clamped * Double(toc.count)).rounded(.down))))
        let label = toc[idx].label
        return label.isEmpty ? displayChapter : label
    }

    func stepSearchHit(delta: Int) {
        guard !searchHits.isEmpty else { return }
        let current = activeSearchHitIndex ?? 0
        let next = (current + delta + searchHits.count) % searchHits.count
        activeSearchHitIndex = next
        jump(searchHits[next].cfi, searchHit: true)
    }

    func dismissSearchNavigator() {
        activeSearchHitIndex = nil
        controller.clearSearch()
    }

    func jump(_ target: String, searchHit: Bool = false) {
        onDismissPeek?()
        searchRequestID += 1
        onManualTurn?()
        controller.goTo(target, searchHit: searchHit)
        setChrome(false)
    }

    func goBack() {
        onDismissPeek?()
        controller.back()
        setChrome(false)
    }

    func search(_ query: String) {
        let word = query.trimmingCharacters(in: .whitespacesAndNewlines)
        lastSearchQuery = query
        searchRequestID += 1
        searchHits = []
        activeSearchHitIndex = nil
        searchFailed = false
        searching = !word.isEmpty
        if word.isEmpty { controller.clearSearch() }
        else { controller.search(word, requestID: searchRequestID) }
    }

    func clearSearch() { search("") }

    func toggleBookmark() async {
        guard let life, !bookmarkBusy, !bookmarkLocation.cfi.isEmpty else { return }
        let location = bookmarkLocation
        if !location.ids.isEmpty {
            await removeBookmarks(location.ids)
            return
        }
        bookmarkBusy = true
        defer { bookmarkBusy = false }
        do {
            let mark = try await life.addBookBookmark(
                bookId: book.id, cfi: location.cfi, fraction: fraction, chapter: displayChapter, excerpt: location.excerpt
            )
            bookmarks.removeAll { $0.id == mark.id }
            bookmarks.append(mark)
            controller.setBookmarks(bookmarks)
            HibiHaptics.selection()
        } catch {
            life.showNotice("书签没存上：\(error.localizedDescription)")
        }
    }

    func removeBookmarks(_ ids: [Int]) async {
        guard let life, !bookmarkBusy else { return }
        bookmarkBusy = true
        defer {
            bookmarkBusy = false
            controller.setBookmarks(bookmarks)
        }
        do {
            for id in ids {
                try await life.deleteBookBookmark(bookId: book.id, bookmarkId: id)
                bookmarks.removeAll { $0.id == id }
            }
            HibiHaptics.selection()
        } catch {
            life.showNotice("书签没删掉：\(error.localizedDescription)")
        }
    }

    // MARK: 进度与时长

    private func tick() {
        let now = Date()
        let dt = min(now.timeIntervalSince(lastTick), 60)
        lastTick = now
        if foreground, phase == .ready, now.timeIntervalSince(lastActive) < Self.idleCutoff {
            pendingSeconds += max(0, dt)
        }
    }

    private func scheduleSave() {
        saveTask?.cancel()
        saveTask = Task { [weak self] in
            try? await Task.sleep(for: .milliseconds(1500))
            guard !Task.isCancelled, let self else { return }
            self.saveTask = nil
            self.saveNow()
        }
    }

    @discardableResult
    func saveNow() -> Task<Void, Never>? {
        saveTask?.cancel()
        saveTask = nil
        tick()
        guard let life, phase == .ready, !cfi.isEmpty, life.books.pendingConflict?.bookId != book.id else { return nil }
        let secs = pendingSeconds.rounded(.down)
        pendingSeconds -= secs
        let p = PendingBookProgress(
            bookId: book.id, cfi: cfi, fraction: fraction, chapterTitle: displayChapter,
            chapterIndex: currentChapterIndex,
            pendingSeconds: secs, prefs: prefs, updatedAt: Date()
        )
        return life.reportBookProgress(p)
    }

    func enterForeground() {
        foreground = true
        lastTick = Date()
        poke()
        Task { await life?.flushPendingBookProgress() }
    }

    func enterBackground() {
        tick()
        foreground = false
        saveNow()
    }

    func close() async {
        guard tickTask != nil || opened else { return }
        tickTask?.cancel()
        tickTask = nil
        refreshTask?.cancel()
        saveNow()
        opened = false
        controller.close()
    }

    // MARK: 排版

    func updatePrefs(_ change: (inout BookPrefs) -> Void) {
        let old = prefs
        change(&prefs)
        guard prefs != old else { return }
        let onlyNativeToggle =
            old.theme == prefs.theme &&
            old.font == prefs.font &&
            old.flow == prefs.flow &&
            old.face == prefs.face &&
            old.lineHeight == prefs.lineHeight &&
            old.margin == prefs.margin &&
            old.letterSpacing == prefs.letterSpacing &&
            old.paraSpacing == prefs.paraSpacing &&
            old.customFont == prefs.customFont &&
            old.writingMode == prefs.writingMode &&
            old.turnMode == prefs.turnMode &&
            old.aidMode == prefs.aidMode &&
            old.furiganaMode == prefs.furiganaMode &&
            old.furiganaStyle == prefs.furiganaStyle &&
            old.tapLookup == prefs.tapLookup
        if !onlyNativeToggle {
            controller.setPrefs(prefs)
        }
        scheduleSave()
        if prefs.aidMode != old.aidMode || prefs.furiganaMode != old.furiganaMode {
            Task { await refreshEnhancement(chapter: currentChapterIndex) }
        }
    }

    func refreshEnhancement(chapter: Int) async {
        guard let life, prefs.aidMode != .off else { return }
        let targetBookID = book.id
        let aid = prefs.aidMode.rawValue
        let furi = prefs.furiganaMode.rawValue
        let mode = spoilerMode
        let store = life.books.local
        let cached = await Task.detached(priority: .userInitiated) {
            store.loadEnhancement(bookId: targetBookID, chapter: chapter, aidMode: aid, furiganaMode: furi, spoilerMode: mode)
        }.value
        guard currentChapterIndex == chapter, prefs.aidMode.rawValue == aid, prefs.furiganaMode.rawValue == furi, mode == spoilerMode else { return }
        if let cached {
            enhancement = cached
            controller.setEnhancement(cached)
        }
        if let enh = await life.fetchBookChapterEnhancement(
            bookId: targetBookID, chapter: chapter,
            furiganaMode: furi, aidMode: aid, spoilerMode: mode
        ) {
            guard currentChapterIndex == chapter, prefs.aidMode.rawValue == aid, prefs.furiganaMode.rawValue == furi, mode == spoilerMode, self.book.id == targetBookID, enh.bookId == 0 || enh.bookId == targetBookID else { return }
            enhancement = enh
            spoilerMode = enh.spoilerBoundary.spoilerMode
            controller.setEnhancement(enh)
            Task { [weak self] in
                guard let self, let life = self.life, self.book.id == targetBookID else { return }
                _ = await life.fetchBookChapterEnhancement(
                    bookId: targetBookID, chapter: chapter + 1,
                    furiganaMode: furi, aidMode: aid, spoilerMode: self.spoilerMode
                )
            }
        }
    }

    func applySpoilerMode(_ mode: String) async {
        guard let life else { return }
        await life.setBookSpoilerMode(bookId: book.id, mode: mode)
        await refreshEnhancement(chapter: currentChapterIndex)
    }

    // MARK: 划线

    func addHighlight(from sel: ReaderSelection, color: String = "amber") async -> BookHighlight? {
        guard let life else { return nil }
        do {
            let h = try await life.addBookHighlight(bookId: book.id, cfi: sel.cfi, quote: sel.quote, chapterTitle: sel.chapterTitle, color: color)
            highlights.insert(h, at: 0)
            controller.addHighlight(h)
            controller.deselect()
            selection = nil
            return h
        } catch {
            life.showNotice("划线没存上：\(error.localizedDescription)")
            return nil
        }
    }

    func saveNote(_ h: BookHighlight, note: String) async {
        guard let life else { return }
        do {
            let updated = try await life.updateBookHighlight(bookId: book.id, highlightId: h.id, note: note)
            replace(updated)
        } catch {
            life.showNotice("想法没存上：\(error.localizedDescription)")
        }
    }

    func recolor(_ h: BookHighlight, color: String) async {
        guard let life else { return }
        do {
            let updated = try await life.updateBookHighlight(bookId: book.id, highlightId: h.id, color: color)
            replace(updated)
            controller.addHighlight(updated)
        } catch {
            life.showNotice("没改成：\(error.localizedDescription)")
        }
    }

    func remove(_ h: BookHighlight) async {
        guard let life else { return }
        do {
            try await life.deleteBookHighlight(bookId: book.id, highlightId: h.id)
            highlights.removeAll { $0.id == h.id || $0.cfi == h.cfi }
            controller.removeHighlight(cfi: h.cfi)
        } catch {
            life.showNotice("没删掉：\(error.localizedDescription)")
        }
    }

    private func replace(_ h: BookHighlight) {
        if let i = highlights.firstIndex(where: { $0.id == h.id || $0.cfi == h.cfi }) { highlights[i] = h }
    }

    func askPrefill(quote: String, chapter: String) -> String {
        let where_ = chapter.isEmpty ? "" : "「\(chapter)」"
        return "我在读《\(book.displayTitle)》\(where_)，读到这一段想和你聊聊：\n「\(quote)」"
    }
}

// MARK: - 书签丝带形状（Apple Books 极简燕尾）

private struct BookmarkRibbonShape: Shape {
    func path(in rect: CGRect) -> Path {
        var p = Path()
        p.move(to: CGPoint(x: rect.minX, y: rect.minY))
        p.addLine(to: CGPoint(x: rect.maxX, y: rect.minY))
        p.addLine(to: CGPoint(x: rect.maxX, y: rect.maxY))
        p.addLine(to: CGPoint(x: rect.midX, y: rect.maxY - 6))
        p.addLine(to: CGPoint(x: rect.minX, y: rect.maxY))
        p.closeSubpath()
        return p
    }
}

// MARK: - Apple Books 极细进度滑轨（替换粗重系统 UISlider）

private struct ReaderProgressScrubber: View {
    @Binding var value: Double
    let isRTL: Bool
    let theme: BookPrefs.Theme
    let onEditingChanged: (Bool) -> Void

    @State private var dragging = false

    private var clamped: Double { min(max(value, 0), 1) }

    var body: some View {
        GeometryReader { geo in
            let w = max(1, geo.size.width)
            let ratio = isRTL ? (1 - clamped) : clamped
            let thumbX = ratio * w

            ZStack(alignment: .leading) {
                Capsule()
                    .fill(theme.ink.opacity(theme.isDark ? 0.18 : 0.13))
                    .frame(height: 3)

                Capsule()
                    .fill(theme.accent.opacity(0.92))
                    .frame(width: max(3, clamped * w), height: 3)
                    .frame(maxWidth: .infinity, alignment: isRTL ? .trailing : .leading)

                Circle()
                    .fill(theme.isDark ? Color(white: 0.94) : Color.white)
                    .frame(width: dragging ? 18 : 13, height: dragging ? 18 : 13)
                    .overlay(Circle().strokeBorder(theme.ink.opacity(0.18), lineWidth: 0.5))
                    .shadow(color: .black.opacity(theme.isDark ? 0.40 : 0.18), radius: dragging ? 6 : 3, x: 0, y: 1.5)
                    .position(x: min(max(thumbX, 7), w - 7), y: geo.size.height / 2)
                    .animation(.spring(response: 0.22, dampingFraction: 0.78), value: dragging)
            }
            .frame(maxHeight: .infinity)
            .contentShape(Rectangle())
            .gesture(
                DragGesture(minimumDistance: 0)
                    .onChanged { g in
                        if !dragging {
                            dragging = true
                            onEditingChanged(true)
                            HibiHaptics.light()
                        }
                        let raw = min(max(Double(g.location.x / w), 0), 1)
                        value = isRTL ? (1 - raw) : raw
                    }
                    .onEnded { g in
                        let raw = min(max(Double(g.location.x / w), 0), 1)
                        value = isRTL ? (1 - raw) : raw
                        dragging = false
                        onEditingChanged(false)
                        HibiHaptics.selection()
                    }
            )
        }
        .frame(height: 44)
        .accessibilityElement(children: .ignore)
        .accessibilityAdjustableAction { direction in
            let next = min(max(clamped + (direction == .increment ? 0.01 : -0.01), 0), 1)
            onEditingChanged(true)
            value = next
            onEditingChanged(false)
        }
        .accessibilityLabel("阅读进度")
        .accessibilityValue("\(Int((clamped * 100).rounded()))%")
    }
}

// MARK: - L1 轻浮卡（单点 <ruby> 或误读提示时直接浮出，不打断心流）

private struct ReaderLookupPeekCard: View {
    @Environment(ShuxiModel.self) private var life
    @Bindable var session: BookReaderSession
    let context: BookReaderView.ExplainContext
    let theme: BookPrefs.Theme
    let onDismiss: () -> Void
    let onExpand: (BookLookupEntry?) -> Void
    let onSystemDict: (String) -> Void
    let onAskNijika: () -> Void

    @State private var entry: BookLookupEntry?
    @State private var loading = false
    @State private var remoteEnriched = false
    @State private var copiedWord = false
    @State private var wordSpeaker = AVSpeechSynthesizer()

    private var displayTitle: String {
        if let s = entry?.surface, !s.isEmpty { return s }
        return String(context.quote.prefix(24))
    }

    private var metaLine: String {
        guard let ent = entry else { return "" }
        let r = (!ent.reading.isEmpty && ent.reading != ent.surface) ? ent.reading : ""
        return [r, ent.pos, ent.jlpt].filter { !$0.isEmpty }.joined(separator: " · ")
    }

    private var l1Display: String { entry?.l1WithoutReadingPrefix ?? "" }

    private var canMarkReadingKnown: Bool {
        let lang = entry?.lang ?? (session.isJapaneseBook ? "ja" : "en")
        guard lang == "ja" else { return false }
        let s = displayTitle
        return s.unicodeScalars.contains { (0x4E00...0x9FFF).contains($0.value) }
            && (entry?.targetKind ?? "lexicon") == "lexicon"
    }

    var body: some View {
        VStack(alignment: .leading, spacing: 10) {
            HStack(alignment: .firstTextBaseline, spacing: 8) {
                Text(displayTitle)
                    .font(.system(size: 17, weight: .semibold))
                    .foregroundStyle(theme.ink)
                    .lineLimit(1)
                if !metaLine.isEmpty {
                    Text(metaLine)
                        .font(.system(size: 12.5))
                        .foregroundStyle(theme.ink.opacity(0.62))
                        .lineLimit(1)
                }
                Spacer(minLength: 4)
                if remoteEnriched {
                    Text("语境")
                        .font(.system(size: 10, weight: .semibold))
                        .foregroundStyle(theme.accent)
                        .padding(.horizontal, 6)
                        .padding(.vertical, 2)
                        .background(theme.accent.opacity(theme.isDark ? 0.18 : 0.12), in: Capsule())
                }
                Button {
                    HibiHaptics.light()
                    speakSurface()
                } label: {
                    Image(systemName: "speaker.wave.2")
                        .font(.system(size: 12, weight: .semibold))
                        .foregroundStyle(theme.ink.opacity(0.68))
                        .frame(width: 30, height: 30)
                        .background(theme.ink.opacity(0.07), in: Circle())
                }
                .buttonStyle(.plain)
                .accessibilityLabel("朗读词条发音")
                Button {
                    UIPasteboard.general.string = displayTitle
                    HibiHaptics.selection()
                    copiedWord = true
                } label: {
                    Image(systemName: copiedWord ? "checkmark" : "doc.on.doc")
                        .font(.system(size: 11.5, weight: .semibold))
                        .foregroundStyle(copiedWord ? theme.accent : theme.ink.opacity(0.62))
                        .frame(width: 30, height: 30)
                        .background(theme.ink.opacity(0.07), in: Circle())
                }
                .buttonStyle(.plain)
                .accessibilityLabel("复制词条")
                Button {
                    HibiHaptics.light()
                    onDismiss()
                } label: {
                    Image(systemName: "xmark")
                        .font(.system(size: 11, weight: .semibold))
                        .foregroundStyle(theme.ink.opacity(0.55))
                        .frame(width: 30, height: 30)
                        .background(theme.ink.opacity(0.08), in: Circle())
                }
                .buttonStyle(.plain)
                .accessibilityLabel("关闭查词浮卡")
            }

            if loading && entry == nil {
                HStack(spacing: 8) {
                    ProgressView().controlSize(.small).tint(theme.accent)
                    Text("查询词典中…")
                        .font(.system(size: 13))
                        .foregroundStyle(theme.ink.opacity(0.58))
                }
                .padding(.vertical, 2)
            } else if entry != nil, !l1Display.isEmpty {
                Text(l1Display)
                    .font(.system(size: 14.5))
                    .foregroundStyle(theme.ink.opacity(0.90))
                    .lineSpacing(3)
                    .lineLimit(3)
                    .fixedSize(horizontal: false, vertical: true)
            } else {
                Text("暂无快查释义，点右侧「精解」结合语境展开。")
                    .font(.system(size: 13.5))
                    .foregroundStyle(theme.ink.opacity(0.62))
            }

            ScrollView(.horizontal, showsIndicators: false) {
                HStack(spacing: 8) {
                    if canMarkReadingKnown {
                        peekAction("读音我会", emphasized: true) {
                            HibiHaptics.success()
                            let ent = entry
                            let targetKey = ent?.targetKey.isEmpty == false ? ent!.targetKey : displayTitle
                            let reading = ent?.reading ?? ""
                            // 0ms 原地剥离本页该词 <ruby>，无需整章重绘闪烁
                            session.controller.stripFurigana(displayTitle)
                            onDismiss()
                            Task {
                                _ = await life.sendBookCognitionFeedback(
                                    kind: "known_reading",
                                    lang: ent?.lang ?? "ja",
                                    targetKind: "lexicon",
                                    targetKey: targetKey,
                                    bookId: session.book.id,
                                    chapter: session.currentChapterIndex,
                                    quote: context.quote,
                                    detail: "",
                                    reading: reading
                                )
                            }
                        }
                    }
                    peekAction("已掌握") {
                        HibiHaptics.selection()
                        let ent = entry
                        let targetKey = ent?.targetKey.isEmpty == false ? ent!.targetKey : displayTitle
                        let reading = ent?.reading ?? ""
                        onDismiss()
                        Task {
                            let ok = await life.sendBookCognitionFeedback(
                                kind: "mastered_less",
                                lang: ent?.lang ?? (session.isJapaneseBook ? "ja" : "en"),
                                targetKind: ent?.targetKind ?? "lexicon",
                                targetKey: targetKey,
                                bookId: session.book.id,
                                chapter: session.currentChapterIndex,
                                quote: context.quote,
                                detail: "",
                                reading: reading
                            )
                            if ok { await session.refreshEnhancement(chapter: session.currentChapterIndex) }
                        }
                    }
                    peekAction("系统词典") {
                        HibiHaptics.light()
                        onSystemDict(displayTitle)
                    }
                    peekAction("精解", systemImage: "chevron.up") {
                        HibiHaptics.light()
                        onExpand(entry)
                    }
                    peekAction("问小夏") {
                        HibiHaptics.light()
                        onAskNijika()
                    }
                }
            }
        }
        .padding(.horizontal, 16)
        .padding(.vertical, 13)
        .shuxiGlassCard(cornerRadius: 20, hairline: theme.hairline, isDark: theme.isDark)
        .task(id: context.id) {
            copiedWord = false
            remoteEnriched = false
            entry = context.entry
            let lang = session.enhancement?.language.isEmpty == false
                ? session.enhancement!.language
                : (session.isJapaneseBook ? "ja" : "en")
            if entry == nil {
                // 先查本机原生 SQLite3 三语离线词典（<3ms 零网络延迟）
                if let offlineHit = BookOfflineDictionary.shared.lookup(surface: context.quote, lang: lang) {
                    entry = offlineHit
                }
            }
            if entry == nil || entry?.hintChannel == "offline_sqlite" {
                let hadOffline = (entry != nil)
                loading = !hadOffline
                if let remote = await life.lookupBookWord(
                    bookId: session.book.id,
                    chapter: session.currentChapterIndex,
                    surface: context.quote,
                    lang: lang,
                    pIdx: context.pIdx,
                    sentence: context.sentence,
                    paragraph: context.paragraph
                ), !remote.l1.isEmpty {
                    entry = remote
                    if hadOffline { remoteEnriched = true }
                }
                loading = false
            }
        }
    }

    private func speakSurface() {
        let text = (entry?.reading.isEmpty == false && (entry?.lang ?? "") == "ja") ? entry!.reading : displayTitle
        guard !text.isEmpty else { return }
        if wordSpeaker.isSpeaking { wordSpeaker.stopSpeaking(at: .immediate) }
        let utt = AVSpeechUtterance(string: text)
        let lang = entry?.lang ?? (session.isJapaneseBook ? "ja" : "en")
        let locale = lang == "ja" ? "ja-JP" : (lang == "zh" ? "zh-CN" : "en-US")
        utt.voice = AVSpeechSynthesisVoice(language: locale)
        utt.rate = AVSpeechUtteranceDefaultSpeechRate * 0.92
        wordSpeaker.speak(utt)
    }

    private func peekAction(_ title: String, systemImage: String? = nil, emphasized: Bool = false, action: @escaping () -> Void) -> some View {
        Button(action: action) {
            HStack(spacing: 3) {
                Text(title)
                if let systemImage {
                    Image(systemName: systemImage).font(.system(size: 10, weight: .semibold))
                }
            }
            .font(.system(size: 13, weight: emphasized ? .semibold : .medium))
            .foregroundStyle(emphasized ? theme.accent : theme.ink.opacity(0.88))
            .padding(.horizontal, 12)
            .frame(height: 36)
            .background(
                emphasized ? theme.accent.opacity(theme.isDark ? 0.20 : 0.14) : theme.ink.opacity(theme.isDark ? 0.10 : 0.065),
                in: Capsule()
            )
            .contentShape(Capsule())
        }
        .buttonStyle(.plain)
    }
}

// MARK: - 全屏阅读页

/// 共读提问上下文：在书箱页内抽屉直接直连虹夏主线对话，附带防剧透范围与当前段落引用。
struct ReadingQuestion: Identifiable {
    let id = UUID()
    let book: LibraryBook
    let quote: String
    let chapter: String
    let prefill: String
}

struct BookReaderView: View {
    @Environment(ShuxiModel.self) private var life
    @Environment(\.scenePhase) private var scenePhase
    @Environment(\.hkPalette) private var appPalette
    @Environment(\.accessibilityReduceMotion) private var reduceMotion
    @State private var session: BookReaderSession
    @State private var activeSheet: ActiveReaderSheet?
    @State private var pendingSheet: ActiveReaderSheet?
    private var tts: BookTTSPlayer { life.books.ttsPlayer }
    @State private var peekTarget: ExplainContext?
    @State private var footnoteText = ""
    @State private var lightboxImage: UIImage?
    @State private var savedSystemBrightness: CGFloat?
    @State private var readerBrightnessOverride: CGFloat?

    struct SystemDictItem: Identifiable {
        let id = UUID()
        let term: String
    }

    struct ExplainContext: Identifiable {
        let id = UUID()
        let quote: String
        let chapter: String
        let entry: BookLookupEntry?
        var pIdx: Int? = nil
        var sentence: String = ""
        var paragraph: String = ""
        var isWordLookup: Bool = false
        var tapRect: CGRect? = nil
    }

    enum ActiveReaderSheet: Identifiable {
        case contents
        case appearance
        case search
        case ttsVoices
        case coReading(ReadingQuestion)
        case explain(ExplainContext)
        case systemDict(SystemDictItem)
        case pronunciation(SystemDictItem)
        case editHighlight(BookHighlight)

        var id: String {
            switch self {
            case .contents: return "contents"
            case .appearance: return "appearance"
            case .search: return "search"
            case .ttsVoices: return "ttsVoices"
            case .coReading(let q): return "co-\(q.id.uuidString)"
            case .explain(let e): return "ex-\(e.id.uuidString)"
            case .systemDict(let s): return "dict-\(s.id.uuidString)"
            case .pronunciation(let p): return "pron-\(p.id.uuidString)"
            case .editHighlight(let h): return "hl-\(h.id)"
            }
        }
    }

    private func presentSheet(_ next: ActiveReaderSheet) {
        if activeSheet != nil {
            pendingSheet = next
            activeSheet = nil
        } else {
            activeSheet = next
        }
    }

    init(book: LibraryBook, followPlayback: Bool) {
        _session = State(initialValue: BookReaderSession(book: book, followPlayback: followPlayback))
    }

    private var theme: BookPrefs.Theme { session.prefs.theme.resolved(appPalette.isLight ? .light : .dark) }
    private var isTranscriptMode: Bool {
        life.books.readerDisplayMode == .dramaTranscript && tts.isPlayingBook(session.book.id)
    }
    private var fade: Animation? { reduceMotion ? nil : .easeOut(duration: 0.16) }
    private var springPop: Animation? { reduceMotion ? nil : .spring(response: 0.30, dampingFraction: 0.84) }

    var body: some View {
        GeometryReader { geo in
            ZStack {
                theme.paper.ignoresSafeArea()

                FoliateReaderWebView(
                    controller: session.controller,
                    background: theme.paperUI,
                    flow: session.prefs.flow,
                    pageTransition: session.prefs.pageTransition,
                    isRTL: session.isRTL,
                    reduceMotion: reduceMotion,
                    listeningInset: tts.isPlayingBook(session.book.id) ? ReaderAudioBar.height + 8 : 0
                )
                .ignoresSafeArea(.all)
                .opacity(session.phase == .ready && !isTranscriptMode ? 1 : 0)
                .allowsHitTesting(!isTranscriptMode)

                if isTranscriptMode {
                    ShuxiDramaStageView(
                        collapseIcon: "chevron.backward",
                        collapseLabel: "回书架",
                        onCollapse: { Task { await closeReader() } },
                        onSwitchToOriginal: {
                            withAnimation(fade) { life.books.readerDisplayMode = .originalText }
                            tts.syncReaderToActivePlaybackIfNeeded(followActiveChapter: true)
                        },
                        onHighlight: { sent in
                            Task { await highlightTTSSentence(sent) }
                        },
                        onAsk: { sent in
                            ask(quote: sent.text, chapter: session.displayChapter)
                        }
                    )
                    .environment(life)
                    .transition(.opacity)
                } else if session.phase != .ready {
                    statusLayer
                } else {
                    chrome

                    if let peek = peekTarget {
                        Color.clear
                            .contentShape(Rectangle())
                            .ignoresSafeArea()
                            .onTapGesture {
                                withAnimation(fade) { peekTarget = nil }
                            }
                        peekOverlay(peek, viewportHeight: geo.size.height)
                            .transition(.opacity.combined(with: .scale(scale: 0.96)))
                    }

                    if let sel = session.selection {
                        selectionBar(sel, viewportHeight: geo.size.height)
                            .transition(.opacity.combined(with: .scale(scale: 0.96)))
                    }

                    if !footnoteText.isEmpty {
                        Color.clear
                            .contentShape(Rectangle())
                            .ignoresSafeArea()
                            .onTapGesture { withAnimation(fade) { footnoteText = "" } }
                        VStack {
                            Spacer(minLength: 0)
                            ReaderFootnoteCard(text: footnoteText, theme: theme) {
                                withAnimation(fade) { footnoteText = "" }
                            }
                            .padding(.horizontal, 16)
                            .padding(.bottom, bottomOverlayClearance)
                        }
                        .transition(.opacity.combined(with: .move(edge: .bottom)))
                    }

                    if let img = lightboxImage {
                        BookImageLightboxView(image: img) {
                            withAnimation(fade) { lightboxImage = nil }
                        }
                        .zIndex(50)
                        .transition(.opacity)
                    }
                }
            }
        }
        .animation(fade, value: session.chromeVisible)
        .animation(fade, value: session.canGoBack)
        .animation(fade, value: session.selection)
        .animation(fade, value: session.phase)
        .animation(fade, value: tts.isActive)
        .animation(fade, value: life.books.readerDisplayMode)
        .animation(fade, value: footnoteText.isEmpty)
        .animation(fade, value: lightboxImage != nil)
        .animation(springPop, value: session.marked)
        .animation(springPop, value: peekTarget?.id)
        .preferredColorScheme(isTranscriptMode || theme.isDark ? .dark : .light)
        .statusBarHidden(session.phase == .ready && !session.chromeVisible && lightboxImage == nil && !isTranscriptMode)
        .persistentSystemOverlays((session.chromeVisible || isTranscriptMode) ? .automatic : .hidden)
        .task { await session.start(life) }
        .onDisappear {
            tts.detachSession(session)
            restoreSystemBrightness()
            UIApplication.shared.isIdleTimerDisabled = false
            Task {
                await session.close()
                if session.book.id < 0 { await life.flushAllOfflineBookData() }
            }
        }
        .onChange(of: session.phase) { _, next in
            if next == .ready {
                tts.attach(session: session, life: life)
            }
        }
        .onChange(of: session.displayChapter) { _, next in
            if tts.isPlayingBook(session.book.id) && session.currentChapterIndex == tts.activeChapterIndex {
                tts.syncChapterTitleFromReader(next)
            }
        }
        .onChange(of: session.prefs.keepAwake) { _, on in
            UIApplication.shared.isIdleTimerDisabled = on
        }
        .onChange(of: scenePhase) { _, p in
            if p == .active {
                session.enterForeground()
                if let custom = readerBrightnessOverride { UIScreen.main.brightness = custom }
                UIApplication.shared.isIdleTimerDisabled = session.prefs.keepAwake
            } else {
                session.enterBackground()
                restoreSystemBrightness()
                UIApplication.shared.isIdleTimerDisabled = false
            }
        }
        .overlay(alignment: .top) {
            if let notice = life.noticeMessage {
                Text(notice).font(.footnote).padding(12).background(.regularMaterial, in: Capsule())
                    .padding(.top, 64).allowsHitTesting(false)
            }
        }
        .sheet(item: $activeSheet, onDismiss: {
            if let next = pendingSheet {
                pendingSheet = nil
                activeSheet = next
            }
        }) { which in
            switch which {
            case .contents:
                ReaderContentsSheet(session: session) { target in
                    activeSheet = nil
                    life.books.readerDisplayMode = .originalText
                    session.jump(target)
                } onEdit: { h in
                    presentSheet(.editHighlight(h))
                }
                .presentationDetents([.medium, .large])
                .presentationDragIndicator(.visible)
            case .appearance:
                ReaderAppearanceSheet(
                    session: session,
                    onBrightnessAdjusted: { val in readerBrightnessOverride = CGFloat(val) }
                )
                .presentationDetents([.height(390), .large])
                .presentationBackgroundInteraction(.enabled(upThrough: .height(390)))
                .presentationDragIndicator(.visible)
            case .search:
                ReaderSearchSheet(session: session) { hit, idx in
                    life.books.readerDisplayMode = .originalText
                    session.activeSearchHitIndex = idx
                    session.jump(hit.cfi, searchHit: true)
                    activeSheet = nil
                }
                .presentationDragIndicator(.visible)
            case .ttsVoices:
                ReaderTTSVoicesSheet(player: tts, theme: theme)
                    .environment(life)
                    .presentationDetents([.large])
                    .presentationDragIndicator(.visible)
            case .coReading(let shown):
                ReaderCoReadingSheet(
                    bookId: shown.book.id,
                    bookTitle: shown.book.displayTitle, chapter: shown.chapter,
                    quote: shown.quote, initialPrefill: shown.prefill, spoilerMode: session.spoilerMode,
                    onClose: {
                        life.books.visibleChatBookID = nil
                    }
                )
                .onAppear { life.books.visibleChatBookID = shown.book.id }
                .presentationDetents([.medium, .large])
                .presentationDragIndicator(.visible)
            case .explain(let target):
                ReaderExplainSheet(
                    session: session,
                    quote: target.quote,
                    chapter: target.chapter,
                    initialEntry: target.entry,
                    pIdx: target.pIdx,
                    sentence: target.sentence,
                    paragraph: target.paragraph,
                    isWordLookup: target.isWordLookup,
                    onSystemDict: { term in
                        presentSheet(.systemDict(SystemDictItem(term: term)))
                    }
                ) { q, ch in
                    ask(quote: q, chapter: ch)
                }
                .presentationDetents([.medium, .large])
                .presentationDragIndicator(.visible)
            case .systemDict(let item):
                SystemDictionarySheet(term: item.term)
                    .ignoresSafeArea()
            case .pronunciation(let item):
                ReaderTTSPronunciationQuickSheet(
                    initialSource: item.term,
                    bookId: session.book.id,
                    lang: tts.currentBookLangCode,
                    theme: theme,
                    player: tts
                )
                .environment(life)
                .presentationDetents([.height(340), .medium])
                .presentationDragIndicator(.visible)
            case .editHighlight(let h):
                HighlightNoteSheet(session: session, highlight: h) { quote, chapter in
                    ask(quote: quote, chapter: chapter)
                }
                .presentationDetents([.medium, .large])
                .presentationDragIndicator(.visible)
            }
        }
        .onChange(of: life.books.pendingJump?.cfi) { _, _ in
            guard session.phase == .ready, let cfi = life.consumePendingJump(for: session.book.id), !cfi.isEmpty else { return }
            life.books.readerDisplayMode = .originalText
            session.jump(cfi)
        }
        .onAppear {
            if savedSystemBrightness == nil {
                savedSystemBrightness = UIScreen.main.brightness
            }
            UIApplication.shared.isIdleTimerDisabled = session.prefs.keepAwake
            tts.attach(session: session, life: life)
            session.hasActivePeek = { peekTarget != nil }
            session.onDismissPeek = {
                if peekTarget != nil { peekTarget = nil }
            }
            session.onHighlightTap = { h in
                peekTarget = nil
                presentSheet(.editHighlight(h))
            }
            session.onCueTap = { cue in
                HibiHaptics.light()
                let ent = BookLookupEntry(
                    targetKind: "grammar",
                    targetKey: cue.patternKey,
                    lang: session.enhancement?.language ?? "ja",
                    surface: cue.surface,
                    l1: cue.l1, l2: cue.l2, l3: cue.l3, l4: cue.l4
                )
                peekTarget = ExplainContext(
                    quote: cue.sentence.isEmpty ? cue.surface : cue.sentence,
                    chapter: session.displayChapter,
                    entry: ent,
                    pIdx: cue.pIdx,
                    sentence: cue.sentence
                )
            }
            session.onWordTap = { tap in
                HibiHaptics.light()
                let fast = session.enhancement?.match(quote: tap.surface)
                peekTarget = ExplainContext(
                    quote: tap.surface,
                    chapter: session.displayChapter,
                    entry: fast,
                    pIdx: tap.pIdx,
                    sentence: tap.sentence,
                    paragraph: tap.paragraph,
                    isWordLookup: true,
                    tapRect: tap.rect
                )
            }
            session.onImageTap = { dataURL in
                if let comma = dataURL.firstIndex(of: ","),
                   let data = Data(base64Encoded: String(dataURL[dataURL.index(after: comma)...])),
                   let img = UIImage(data: data) {
                    HibiHaptics.light()
                    withAnimation(fade) { lightboxImage = img }
                }
            }
            session.onFootnote = { txt in
                HibiHaptics.light()
                withAnimation(fade) { footnoteText = txt }
            }
            session.onManualTurn = {
                tts.noteUserTurnedPage()
            }
        }
    }

    // MARK: L1 轻查词浮卡定位（永远避开刚点到的字）

    private func peekOverlay(_ peek: ExplainContext, viewportHeight: CGFloat) -> some View {
        let wordInTopHalf = (peek.tapRect?.midY ?? (viewportHeight * 0.4)) < (viewportHeight * 0.48)
        return VStack {
            if wordInTopHalf { Spacer(minLength: 0) }
            ReaderLookupPeekCard(
                session: session,
                context: peek,
                theme: theme,
                onDismiss: { peekTarget = nil },
                onExpand: { resolved in
                    peekTarget = nil
                    presentSheet(.explain(ExplainContext(
                        quote: peek.quote,
                        chapter: peek.chapter,
                        entry: resolved ?? peek.entry,
                        pIdx: peek.pIdx,
                        sentence: peek.sentence,
                        paragraph: peek.paragraph,
                        isWordLookup: peek.isWordLookup
                    )))
                },
                onSystemDict: { term in
                    peekTarget = nil
                    presentSheet(.systemDict(SystemDictItem(term: term)))
                },
                onAskNijika: {
                    let q = peek.sentence.isEmpty ? peek.quote : peek.sentence
                    let ch = peek.chapter
                    peekTarget = nil
                    ask(quote: q, chapter: ch)
                }
            )
            .padding(.horizontal, 16)
            .padding(.top, wordInTopHalf ? 0 : (session.chromeVisible ? 64 : 16))
            .padding(.bottom, wordInTopHalf ? (session.chromeVisible ? 80 : 28) : 0)
            if !wordInTopHalf { Spacer(minLength: 0) }
        }
    }

    // MARK: 状态层（下载、打开、失败）

    @ViewBuilder
    private var statusLayer: some View {
        VStack(spacing: 14) {
            BookCoverView(book: session.book).frame(width: 104, height: 156)
            Text(session.book.displayTitle)
                .font(.system(size: 19, weight: .semibold))
                .kerning(-0.3)
                .foregroundStyle(theme.ink)
                .multilineTextAlignment(.center)
                .lineLimit(3)
            switch session.phase {
            case .failed(let msg):
                Text(msg)
                    .font(.system(size: 14))
                    .foregroundStyle(theme.ink.opacity(0.62))
                    .multilineTextAlignment(.center)
                HStack(spacing: 10) {
                    capsuleButton("回书架") { Task { await closeReader() } }
                    capsuleButton("再试一次", solid: true) { Task { await session.start(life) } }
                }
                .padding(.top, 6)
            default:
                if let p = life.books.downloadProgress[session.book.id] {
                    ProgressView(value: max(0.02, p))
                        .tint(theme.accent)
                        .frame(width: 160)
                    Text("正在存到本机 \(Int(p * 100))%")
                        .font(.system(size: 13).monospacedDigit())
                        .foregroundStyle(theme.ink.opacity(0.55))
                } else {
                    ProgressView().tint(theme.ink.opacity(0.55))
                }
            }
        }
        .padding(.horizontal, 40)
        .frame(maxWidth: .infinity, maxHeight: .infinity)
        .overlay(alignment: .bottom) {
            if tts.isPlayingBook(session.book.id) {
                readerCompactListeningPill.padding(.bottom, 12)
            }
        }
        .overlay(alignment: .topLeading) {
            if session.phase != .ready {
                glassCircleButton("chevron.backward", label: "回书架") { Task { await closeReader() } }
                    .padding(.leading, 16)
                    .padding(.top, 6)
            }
        }
    }

    // MARK: Apple Books 极简毛玻璃浮层

    @ViewBuilder
    private var chrome: some View {
        VStack(spacing: 0) {
            if session.chromeVisible {
                HStack(spacing: 10) {
                    // 书名与返回全部收进左毛玻璃胶囊，绝不在竖排汉字上裸漂文字
                    Button {
                        HibiHaptics.light()
                        Task { await closeReader() }
                    } label: {
                        HStack(spacing: 6) {
                            Image(systemName: "chevron.backward")
                                .font(.system(size: 15, weight: .semibold))
                            VStack(alignment: .leading, spacing: 0.5) {
                                Text(session.book.displayTitle)
                                    .font(.system(size: 13.5, weight: .semibold))
                                    .kerning(-0.2)
                                    .lineLimit(1)
                                if !session.displayChapter.isEmpty && session.displayChapter != session.book.displayTitle {
                                    Text(session.displayChapter)
                                        .font(.system(size: 10.5))
                                        .opacity(0.62)
                                        .lineLimit(1)
                                }
                            }
                        }
                        .foregroundStyle(theme.ink)
                        .padding(.leading, 12)
                        .padding(.trailing, 14)
                        .frame(height: 44)
                        .shuxiGlassCapsule(hairline: theme.hairline, isDark: theme.isDark)
                    }
                    .buttonStyle(.plain)
                    .accessibilityLabel("回书架")

                    Spacer(minLength: 4)

                    HStack(spacing: 0) {
                        iconButton("list.bullet", label: "目录、书签与划线", width: 38) {
                            peekTarget = nil
                            presentSheet(.contents)
                        }
                        if !tts.isPlayingBook(session.book.id) {
                            iconButton("headphones", label: "开始听书", width: 38) {
                                peekTarget = nil
                                life.books.readerDisplayMode = .originalText
                                Task { await tts.start() }
                            }
                        }
                        // 不用 textformat.size：中文系统下 SF Symbol 会本地化成「大小」二字
                        iconButton("", glyph: "Aa", label: "排版与纸色", width: 38) {
                            peekTarget = nil
                            presentSheet(.appearance)
                        }
                        Menu {
                            Button {
                                peekTarget = nil
                                presentSheet(.search)
                            } label: {
                                Label("书内搜索", systemImage: "magnifyingglass")
                            }
                            Button {
                                Task { await session.toggleBookmark() }
                            } label: {
                                Label(session.marked ? "移除本页书签" : "添加本页书签", systemImage: session.marked ? "bookmark.fill" : "bookmark")
                            }
                            .disabled(session.bookmarkBusy || session.bookmarkLocation.cfi.isEmpty)
                            Divider()
                            Menu {
                                Picker("防剧透", selection: Binding(
                                    get: { session.spoilerMode },
                                    set: { mode in
                                        session.spoilerMode = mode
                                        Task { await session.applySpoilerMode(mode) }
                                    }
                                )) {
                                    Text("保护进度").tag("protect")
                                    Text("重读放开").tag("reread_open")
                                    Text("全部放开").tag("unlocked")
                                }
                            } label: {
                                Label("防剧透保护", systemImage: "eye.slash")
                            }
                        } label: {
                            Image(systemName: session.marked ? "bookmark.fill" : "ellipsis")
                                .font(.system(size: 15, weight: .medium))
                                .foregroundStyle(session.marked ? theme.accent : theme.ink)
                                .frame(width: 38, height: 44)
                                .contentShape(Rectangle())
                        }
                        .accessibilityLabel("更多阅读操作")
                    }
                    .padding(.horizontal, 4)
                    .frame(height: 44)
                    .shuxiGlassCapsule(hairline: theme.hairline, isDark: theme.isDark)
                }
                .padding(.horizontal, 14)
                .padding(.top, 2)
                .transition(.opacity.combined(with: .move(edge: .top)))
            }

            if !session.chromeVisible && session.marked {
                HStack {
                    if !session.isRTL { Spacer() }
                    BookmarkRibbonShape()
                        .fill(theme.accent)
                        .frame(width: 15, height: 24)
                        .shadow(color: theme.accent.opacity(0.32), radius: 4, x: 0, y: 2)
                        .accessibilityLabel("本页有书签")
                    if session.isRTL { Spacer() }
                }
                .padding(.horizontal, 22)
                .allowsHitTesting(false)
                .transition(.move(edge: .top).combined(with: .opacity))
            }

            if let conflict = life.books.pendingConflict, conflict.bookId == session.book.id {
                HStack(spacing: 8) {
                    Text("另一端读到 \(conflict.remote.chapterTitle.isEmpty ? bookPercent(conflict.remote.fraction) : "\(conflict.remote.chapterTitle) · \(bookPercent(conflict.remote.fraction))")")
                        .font(.system(size: 12, weight: .medium))
                        .foregroundStyle(theme.ink)
                        .lineLimit(1)
                    Spacer(minLength: 4)
                    Button("跳过去") {
                        HibiHaptics.selection()
                        let targetCfi = conflict.remote.cfi
                        // 本机不再有自己的位置要守，把被退回的那条待报一起清掉，
                        // 否则下次补传还会拿旧位置再撞一次冲突。
                        life.acceptRemoteBookProgress(bookId: conflict.bookId)
                        if !targetCfi.isEmpty { session.jump(targetCfi) }
                    }
                    .font(.system(size: 12, weight: .semibold))
                    .foregroundStyle(theme.accent)
                    Button("留这") {
                        HibiHaptics.light()
                        let p = PendingBookProgress(
                            bookId: session.book.id, cfi: session.cfi, fraction: session.fraction,
                            chapterTitle: session.displayChapter, chapterIndex: session.currentChapterIndex,
                            pendingSeconds: 0, prefs: session.prefs, updatedAt: Date()
                        )
                        Task { await life.forceSyncBookProgress(p) }
                    }
                    .font(.system(size: 12))
                    .foregroundStyle(theme.ink.opacity(0.65))
                }
                .padding(.horizontal, 14)
                .padding(.vertical, 8)
                .background(.ultraThinMaterial, in: Capsule())
                .overlay(Capsule().strokeBorder(theme.hairline, lineWidth: 0.5))
                .padding(.horizontal, 14)
                .padding(.top, 8)
                .transition(.opacity.combined(with: .move(edge: .top)))
            }

            Spacer(minLength: 0)

            if let hitIdx = session.activeSearchHitIndex, !session.searchHits.isEmpty, session.selection == nil {
                HStack(spacing: 4) {
                    Button {
                        HibiHaptics.selection()
                        session.stepSearchHit(delta: -1)
                    } label: {
                        Image(systemName: "chevron.up")
                            .font(.system(size: 13, weight: .semibold))
                            .frame(width: 36, height: 36)
                            .contentShape(Rectangle())
                    }
                    .accessibilityLabel("上一处匹配")
                    Button {
                        presentSheet(.search)
                    } label: {
                        Text("\(hitIdx + 1) / \(session.searchHits.count)")
                            .font(.system(size: 12.5, weight: .semibold).monospacedDigit())
                            .padding(.horizontal, 6)
                            .frame(minHeight: 36)
                    }
                    Button {
                        HibiHaptics.selection()
                        session.stepSearchHit(delta: 1)
                    } label: {
                        Image(systemName: "chevron.down")
                            .font(.system(size: 13, weight: .semibold))
                            .frame(width: 36, height: 36)
                            .contentShape(Rectangle())
                    }
                    .accessibilityLabel("下一处匹配")
                    Divider().frame(height: 14)
                    Button {
                        HibiHaptics.light()
                        session.dismissSearchNavigator()
                    } label: {
                        Image(systemName: "xmark")
                            .font(.system(size: 11.5, weight: .semibold))
                            .frame(width: 34, height: 36)
                            .contentShape(Rectangle())
                    }
                    .accessibilityLabel("关闭搜索定位")
                }
                .foregroundStyle(theme.ink)
                .buttonStyle(.plain)
                .padding(.horizontal, 8)
                .shuxiGlassCapsule(hairline: theme.hairline, isDark: theme.isDark)
                .padding(.bottom, 10)
                .transition(.opacity)
            } else if session.canGoBack && session.selection == nil {
                Button {
                    HibiHaptics.selection()
                    session.goBack()
                } label: {
                    Label("回到刚才位置", systemImage: "arrow.uturn.backward")
                        .font(.system(size: 13.5, weight: .medium))
                        .padding(.horizontal, 14)
                        .frame(height: 38)
                        .shuxiGlassCapsule(hairline: theme.hairline, isDark: theme.isDark)
                }
                .foregroundStyle(theme.ink)
                .buttonStyle(.plain)
                .padding(.bottom, 10)
                .transition(.opacity)
            } else if session.fraction >= 0.985 && session.selection == nil,
                      let next = life.nextSeriesVolume(after: session.book) {
                Button {
                    session.saveNow()
                    tts.detachSession(session)
                    life.openNextVolume(next)
                } label: {
                    let label = next.series?.displayLabel ?? next.displayTitle
                    Label("下一卷 · \(label)", systemImage: "arrow.right.circle.fill")
                        .font(.system(size: 13.5, weight: .semibold))
                        .padding(.horizontal, 16)
                        .frame(height: 38)
                        .shuxiGlassCapsule(hairline: theme.accent.opacity(0.45), isDark: theme.isDark)
                }
                .foregroundStyle(theme.accent)
                .buttonStyle(.plain)
                .padding(.bottom, 10)
                .transition(.opacity)
            }

            if session.chromeVisible {
                VStack(spacing: 8) {
                    if tts.isPlayingBook(session.book.id) {
                        readerFloatingAudioCapsule
                    }
                    if session.scrubbing {
                        let pct = "\(Int((min(max(session.scrubValue, 0), 1) * 100).rounded()))%"
                        let previewChap = session.previewChapterTitle(for: session.scrubValue)
                        let preview = [previewChap, pct].filter { !$0.isEmpty }.joined(separator: " · ")
                        Text(preview)
                            .font(.system(size: 12.5, weight: .medium).monospacedDigit())
                            .foregroundStyle(theme.ink)
                            .lineLimit(1)
                            .padding(.horizontal, 14)
                            .padding(.vertical, 6)
                            .shuxiGlassCapsule(hairline: theme.hairline, isDark: theme.isDark, interactive: false)
                            .transition(.opacity.combined(with: .scale(scale: 0.94)))
                    }
                    bottomBar
                }
                .padding(.horizontal, 14)
                .padding(.bottom, 4)
                .transition(.opacity.combined(with: .move(edge: .bottom)))
            } else {
                VStack(spacing: 6) {
                    if tts.isPlayingBook(session.book.id) {
                        readerCompactListeningPill
                    }
                    HStack(spacing: 12) {
                        Text(session.displayChapter)
                            .lineLimit(1)
                            .frame(maxWidth: .infinity, alignment: .leading)
                        Text([session.pageLabel, session.percentText].filter { !$0.isEmpty }.joined(separator: " · "))
                            .monospacedDigit()
                    }
                    .font(.system(size: 11))
                    .foregroundStyle(theme.ink.opacity(0.46))
                    .environment(\.layoutDirection, session.isRTL ? .rightToLeft : .leftToRight)
                    .padding(.horizontal, 20)
                    .frame(height: 18)
                    .allowsHitTesting(false)
                }
            }
        }
    }

    private var bottomOverlayClearance: CGFloat {
        let listening = tts.isPlayingBook(session.book.id)
        if session.chromeVisible {
            return listening ? 124 : 76
        }
        return listening ? 76 : 24
    }

    private func returnToSpeech() {
        tts.jumpBackToReadingPosition()
    }

    private func showTranscript() {
        withAnimation(fade) { life.books.readerDisplayMode = .dramaTranscript }
    }

    private var readerFloatingAudioCapsule: some View {
        ReaderAudioBar(
            player: tts, ink: theme.ink, paper: theme.paper,
            fromPage: { Task { await tts.followFromCurrentPage() } },
            returnToSpeech: returnToSpeech, showTranscript: showTranscript,
            voices: { presentSheet(.ttsVoices) }
        )
    }

    private var readerCompactListeningPill: some View {
        HStack(spacing: 0) {
            Button(action: tts.togglePlayPause) {
                Image(systemName: tts.isPlaying ? "pause.fill" : "play.fill")
                    .frame(width: 44, height: 44)
                    .contentShape(Rectangle())
            }
            .accessibilityLabel(tts.isPlaying ? "暂停" : "播放")
            Button(action: tts.userTurnedAway ? returnToSpeech : showTranscript) {
                Label(tts.userTurnedAway ? "回朗读处" : "台本",
                      systemImage: tts.userTurnedAway ? "location.fill" : "waveform")
                    .frame(minHeight: 44).padding(.trailing, 14)
                    .contentShape(Rectangle())
            }
            .accessibilityIdentifier(tts.userTurnedAway ? "reader.return" : "reader.transcript")
        }
        .font(.subheadline.weight(.semibold))
        .buttonStyle(.plain)
        .foregroundStyle(theme.ink)
        .shuxiGlassCapsule(hairline: theme.hairline, isDark: theme.isDark)
    }

    private var bottomBar: some View {
        HStack(spacing: 12) {
            Text(session.scrubbing ? "\(Int((session.scrubValue * 100).rounded()))%" : session.percentText)
                .font(.system(size: 12.5, weight: .semibold).monospacedDigit())
                .foregroundStyle(theme.ink)
                .frame(minWidth: 34, alignment: .leading)

            ReaderProgressScrubber(
                value: Binding(
                    get: { session.scrubbing ? session.scrubValue : session.fraction },
                    set: { session.scrubValue = $0 }
                ),
                isRTL: session.isRTL,
                theme: theme
            ) { editing in
                session.scrubbing = editing
                if !editing {
                    tts.noteUserTurnedPage()
                    session.controller.goToFraction(session.scrubValue)
                    session.setChrome(true)
                }
            }

            if !session.pageLabel.isEmpty {
                Text(session.pageLabel)
                    .font(.system(size: 12).monospacedDigit())
                    .foregroundStyle(theme.ink.opacity(0.58))
                    .lineLimit(1)
            }
        }
        .padding(.horizontal, 16)
        .frame(height: 48)
        .shuxiGlassCapsule(hairline: theme.hairline, isDark: theme.isDark, interactive: false)
    }

    // MARK: 选中文字浮条（贴近选区上下浮出 + 一步五色划线）

    private func selectionBar(_ sel: ReaderSelection, viewportHeight: CGFloat) -> some View {
        let barHalfH: CGFloat = 46
        let topLimit: CGFloat = (session.chromeVisible ? 68 : 24) + barHalfH
        let bottomLimit: CGFloat = max(topLimit, viewportHeight - bottomOverlayClearance - barHalfH)
        let targetY: CGFloat = {
            guard let r = sel.rect, r.height > 0 else { return bottomLimit }
            let above = r.minY - barHalfH - 12
            let below = r.maxY + barHalfH + 12
            if above >= topLimit { return min(above, bottomLimit) }
            if below <= bottomLimit { return max(below, topLimit) }
            return min(max(above, topLimit), bottomLimit)
        }()

        return VStack(spacing: 0) {
            HStack(spacing: 12) {
                ForEach(BookHighlight.colors, id: \.self) { colorName in
                    Button {
                        HibiHaptics.selection()
                        Task { _ = await session.addHighlight(from: sel, color: colorName) }
                    } label: {
                        Circle()
                            .fill(BookHighlightPalette.color(colorName))
                            .frame(width: 20, height: 20)
                            .overlay(Circle().strokeBorder(theme.ink.opacity(0.18), lineWidth: 0.7))
                            .frame(width: 30, height: 34)
                            .contentShape(Rectangle())
                    }
                    .buttonStyle(.plain)
                    .accessibilityLabel("用\(colorName)划线")
                }
                Divider().frame(height: 15)
                selectionAction("想法", compact: true) {
                    Task {
                        if let h = await session.addHighlight(from: sel) { presentSheet(.editHighlight(h)) }
                    }
                }
            }
            .padding(.horizontal, 10)
            .frame(height: 38)

            Rectangle().fill(theme.hairline).frame(height: 0.5)

            HStack(spacing: 0) {
                selectionAction("从这读") {
                    let pIdx = sel.pIdx
                    let quote = sel.quote
                    session.controller.deselect()
                    session.selection = nil
                    Task { await tts.startFromSelection(pIdx: pIdx, quote: quote) }
                }
                Divider().frame(height: 15)
                selectionAction(sel.quote.count <= 16 ? "查词" : "精解") {
                    let hit = session.enhancement?.match(quote: sel.quote)
                    session.controller.deselect()
                    session.selection = nil
                    presentSheet(.explain(ExplainContext(
                        quote: sel.quote,
                        chapter: sel.chapterTitle,
                        entry: hit,
                        pIdx: sel.pIdx,
                        paragraph: sel.paragraph
                    )))
                }
                Divider().frame(height: 15)
                selectionAction("复制") {
                    UIPasteboard.general.string = sel.quote
                    HibiHaptics.success()
                    life.showNotice("已复制到剪贴板")
                    session.controller.deselect()
                    session.selection = nil
                }
                Divider().frame(height: 15)
                selectionAction("问小夏") {
                    ask(quote: sel.quote, chapter: sel.chapterTitle)
                }
                Divider().frame(height: 15)
                Menu {
                    Button("系统词典", systemImage: "book") {
                        let word = sel.quote.trimmingCharacters(in: .whitespacesAndNewlines)
                        session.controller.deselect()
                        session.selection = nil
                        if !word.isEmpty { presentSheet(.systemDict(SystemDictItem(term: word))) }
                    }
                    Button("纠音词典", systemImage: "character.bubble") {
                        let word = sel.quote.trimmingCharacters(in: .whitespacesAndNewlines)
                        session.controller.deselect()
                        session.selection = nil
                        if !word.isEmpty { presentSheet(.pronunciation(SystemDictItem(term: word))) }
                    }
                } label: {
                    Image(systemName: "ellipsis")
                        .frame(width: 36, height: 38)
                        .contentShape(Rectangle())
                }
                .accessibilityLabel("更多选文操作")
            }
        }
        .font(.subheadline.weight(.medium))
        .lineLimit(1)
        .minimumScaleFactor(0.85)
        .foregroundStyle(theme.ink)
        .fixedSize(horizontal: true, vertical: false)
        .shuxiGlassCard(cornerRadius: 18, hairline: theme.hairline, isDark: theme.isDark)
        .frame(maxWidth: .infinity, maxHeight: .infinity, alignment: .top)
        .offset(y: max(12, targetY - barHalfH))
    }

    private func selectionAction(_ title: String, compact: Bool = false, action: @escaping () -> Void) -> some View {
        Button {
            HibiHaptics.light()
            action()
        } label: {
            Text(title)
                .padding(.horizontal, compact ? 6 : 10)
                .frame(minWidth: 42, minHeight: compact ? 36 : 42)
                .contentShape(Rectangle())
        }
        .buttonStyle(.plain)
    }

    private func highlightTTSSentence(_ sent: ReaderTTSSentence) async {
        let cfi = await session.controller.getSentenceCfi(sent.id)
        let targetCfi = cfi.isEmpty ? session.cfi : cfi
        guard !targetCfi.isEmpty else {
            life.showNotice("未能定位该句位置")
            return
        }
        do {
            let h = try await life.addBookHighlight(
                bookId: session.book.id,
                cfi: targetCfi,
                quote: sent.text,
                chapterTitle: session.displayChapter
            )
            session.highlights.insert(h, at: 0)
            session.controller.addHighlight(h)
            HibiHaptics.success()
            life.showNotice("已划线收句")
        } catch {
            life.showNotice("划线没存上：\(error.localizedDescription)")
        }
    }

    // MARK: 动作

    private func ask(quote: String, chapter: String) {
        guard life.owner, life.books.activeReader?.id == session.book.id else { return }
        let excerpt = quote.isEmpty ? session.visibleExcerpt : quote
        let normChap = normalizeBookChapterTitle(chapter)
        let chapterAtSelection = normChap.isEmpty ? session.displayChapter : normChap
        let prefill = excerpt.isEmpty
            ? "我在读《\(session.book.displayTitle)》\(normChap.isEmpty ? "" : "「\(normChap)」")，想和你聊聊"
            : session.askPrefill(quote: excerpt, chapter: normChap)
        session.controller.deselect()
        session.selection = nil
        presentSheet(.coReading(ReadingQuestion(book: session.book, quote: excerpt, chapter: chapterAtSelection, prefill: prefill)))
    }

    private func restoreSystemBrightness() {
        if let saved = savedSystemBrightness, readerBrightnessOverride != nil {
            UIScreen.main.brightness = saved
        }
    }

    private func closeReader() async {
        tts.detachSession(session)
        life.books.readerDisplayMode = .originalText
        restoreSystemBrightness()
        UIApplication.shared.isIdleTimerDisabled = false
        await session.close()
        life.books.activeReader = nil
    }

    // MARK: 小部件

    private func glassCircleButton(_ symbol: String, label: String, action: @escaping () -> Void) -> some View {
        Button {
            HibiHaptics.light()
            action()
        } label: {
            Image(systemName: symbol)
                .font(.system(size: 15, weight: .semibold))
                .foregroundStyle(theme.ink)
                .frame(width: 44, height: 44)
                .shuxiGlassCircle(hairline: theme.hairline, isDark: theme.isDark)
        }
        .buttonStyle(.plain)
        .accessibilityLabel(label)
    }

    private func iconButton(_ symbol: String, glyph: String? = nil, label: String, tinted: Bool = false, width: CGFloat = 44, action: @escaping () -> Void) -> some View {
        Button {
            HibiHaptics.light()
            action()
        } label: {
            Group {
                if let glyph {
                    Text(glyph).font(.system(size: 17, weight: .regular, design: .serif))
                } else {
                    Image(systemName: symbol)
                        .font(.system(size: 15.5, weight: tinted ? .semibold : .regular))
                        .symbolEffect(.variableColor.iterative, isActive: symbol == "waveform" && tts.isPlaying && !reduceMotion)
                }
            }
            .foregroundStyle(tinted ? theme.accent : theme.ink)
            .frame(width: width, height: 44)
            .contentShape(Rectangle())
        }
        .buttonStyle(.plain)
        .accessibilityLabel(label)
    }

    private func capsuleButton(_ title: String, solid: Bool = false, action: @escaping () -> Void) -> some View {
        Button(action: action) {
            Text(title)
                .font(.system(size: 14.5, weight: .medium))
                .foregroundStyle(solid ? theme.paper : theme.ink)
                .padding(.horizontal, 18)
                .frame(height: 40)
                .background(solid ? AnyShapeStyle(theme.ink) : AnyShapeStyle(theme.ink.opacity(0.08)), in: Capsule())
        }
        .buttonStyle(.plain)
    }
}
