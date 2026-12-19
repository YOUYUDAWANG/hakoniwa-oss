import AppKit
import SwiftUI

// MARK: - 漫画排布与分页规则（支持日漫右翻、奇数封面单页、宽图自动单页跨页）

enum MacComicLayout: String, CaseIterable, Codable, Identifiable {
    case rtl
    case ltr
    case double
    case scroll

    var id: String { rawValue }

    var label: String {
        switch self {
        case .rtl: return "日漫右翻"
        case .ltr: return "左开单页"
        case .double: return "双页对开"
        case .scroll: return "条漫滚动"
        }
    }

    var isRightToLeft: Bool {
        self == .rtl || self == .double
    }
}

enum MacComicHelper {
    private static let imageExts: Set<String> = ["jpg", "jpeg", "png", "gif", "webp", "avif", "bmp"]

    static func sortedImageEntries(from entryList: [String]) -> [String] {
        entryList
            .filter { name in
                guard !name.hasSuffix("/"), !name.hasPrefix("__MACOSX/") else { return false }
                let ext = (name as NSString).pathExtension.lowercased()
                return imageExts.contains(ext)
            }
            .sorted { $0.localizedStandardCompare($1) == .orderedAscending }
    }

    static func pageFromCFI(_ cfi: String) -> Int? {
        guard cfi.hasPrefix("cbz:") else { return nil }
        let rest = cfi.dropFirst(4)
        let numStr = rest.prefix { $0.isNumber }
        return Int(numStr)
    }

    /// 计算当前应展示的页码索引组（0-based）。
    /// - `coverSingle == true` 时第 0 页（封面）单独展示，正文从 (1, 2), (3, 4)... 配对；奇数尾页自然单页收尾。
    /// - 宽图（跨页大图）自动独占一屏，不和相邻页硬拼。
    static func pairIndices(
        page: Int,
        count: Int,
        layout: MacComicLayout,
        coverSingle: Bool,
        isWideSpread: (Int) -> Bool = { _ in false }
    ) -> [Int] {
        guard count > 0 else { return [] }
        let clamped = min(max(0, page), count - 1)
        guard layout == .double else { return [clamped] }
        if coverSingle && clamped == 0 { return [0] }
        let start = coverSingle
            ? (clamped % 2 == 1 ? clamped : clamped - 1)
            : (clamped % 2 == 0 ? clamped : clamped - 1)
        let a = min(max(0, start), count - 1)
        if isWideSpread(a) || isWideSpread(clamped) { return [clamped] }
        let b = a + 1
        guard b < count, !isWideSpread(b) else { return [a] }
        return [a, b]
    }
}

struct MacComicPrefs: Codable, Equatable {
    var layout: MacComicLayout = .rtl
    var coverSingle: Bool = true
    var cropBorders: Bool = false
    var smartBackground: Bool = true

    static func load(storageKey: Int) -> MacComicPrefs {
        guard let data = UserDefaults.standard.data(forKey: "hk.mac.comic.prefs.\(storageKey)"),
              let decoded = try? JSONDecoder().decode(MacComicPrefs.self, from: data) else {
            return MacComicPrefs()
        }
        return decoded
    }

    func save(storageKey: Int) {
        if let data = try? JSONEncoder().encode(self) {
            UserDefaults.standard.set(data, forKey: "hk.mac.comic.prefs.\(storageKey)")
        }
    }
}

enum MacComicSource {
    case cbz(LibraryBook)
    case onlineManga(MangaTitle)

    var storageKey: Int {
        switch self {
        case .cbz(let b): return b.id
        case .onlineManga(let m): return -m.id
        }
    }

    var displayTitle: String {
        switch self {
        case .cbz(let b): return b.displayTitle
        case .onlineManga(let m): return m.title
        }
    }
}

// MARK: - 键盘、触控板双指滑翻页与双指捏合缩放监听（AppKit 本地事件监视器，不依赖 0×0 命中测试）

private struct MacComicInputMonitor: NSViewRepresentable {
    var enabled: Bool
    var isScrollMode: Bool
    var onKey: (NSEvent) -> Bool
    var onHorizontalSwipe: (CGFloat) -> Void
    var onMagnify: (CGFloat) -> Void

    func makeCoordinator() -> Coordinator { Coordinator() }

    func makeNSView(context: Context) -> NSView {
        let v = NSView(frame: .zero)
        context.coordinator.hostView = v
        context.coordinator.update(enabled: enabled, isScrollMode: isScrollMode, onKey: onKey, onHorizontalSwipe: onHorizontalSwipe, onMagnify: onMagnify)
        context.coordinator.installIfNeeded()
        return v
    }

    func updateNSView(_ nsView: NSView, context: Context) {
        context.coordinator.hostView = nsView
        context.coordinator.update(enabled: enabled, isScrollMode: isScrollMode, onKey: onKey, onHorizontalSwipe: onHorizontalSwipe, onMagnify: onMagnify)
        context.coordinator.installIfNeeded()
    }

    static func dismantleNSView(_ nsView: NSView, coordinator: Coordinator) {
        coordinator.teardown()
    }

    @MainActor
    final class Coordinator {
        weak var hostView: NSView?
        private var enabled = true
        private var isScrollMode = false
        private var onKey: ((NSEvent) -> Bool)?
        private var onHorizontalSwipe: ((CGFloat) -> Void)?
        private var onMagnify: ((CGFloat) -> Void)?
        private var monitor: Any?
        private var accumX: CGFloat = 0
        private var fired = false

        func update(
            enabled: Bool,
            isScrollMode: Bool,
            onKey: @escaping (NSEvent) -> Bool,
            onHorizontalSwipe: @escaping (CGFloat) -> Void,
            onMagnify: @escaping (CGFloat) -> Void
        ) {
            self.enabled = enabled
            self.isScrollMode = isScrollMode
            self.onKey = onKey
            self.onHorizontalSwipe = onHorizontalSwipe
            self.onMagnify = onMagnify
        }

        func installIfNeeded() {
            guard monitor == nil else { return }
            monitor = NSEvent.addLocalMonitorForEvents(matching: [.keyDown, .scrollWheel, .magnify]) { [weak self] event in
                guard let self, self.enabled, let host = self.hostView, let win = host.window, win.isKeyWindow else {
                    return event
                }
                if win.firstResponder is NSTextView { return event }
                switch event.type {
                case .keyDown:
                    if self.onKey?(event) == true { return nil }
                    return event
                case .magnify:
                    self.onMagnify?(event.magnification)
                    return nil
                case .scrollWheel:
                    guard !self.isScrollMode, event.hasPreciseScrollingDeltas else { return event }
                    if event.phase == .began {
                        self.accumX = 0
                        self.fired = false
                    }
                    let dx = event.scrollingDeltaX
                    let dy = event.scrollingDeltaY
                    if abs(dx) > abs(dy) * 1.4 {
                        if event.momentumPhase != [] { return nil }
                        if !self.fired {
                            let fingerDX = event.isDirectionInvertedFromDevice ? dx : -dx
                            self.accumX += fingerDX
                            if abs(self.accumX) >= 44 {
                                self.fired = true
                                self.onHorizontalSwipe?(self.accumX)
                            }
                        }
                        if event.phase == .ended || event.phase == .cancelled {
                            self.accumX = 0
                            self.fired = false
                        }
                        return nil
                    }
                    if event.phase == .ended || event.phase == .cancelled {
                        self.accumX = 0
                        self.fired = false
                    }
                    return event
                default:
                    return event
                }
            }
        }

        func teardown() {
            if let monitor {
                NSEvent.removeMonitor(monitor)
                self.monitor = nil
            }
        }

        deinit {
            if let monitor {
                NSEvent.removeMonitor(monitor)
            }
        }
    }
}

// MARK: - Mac 原生漫画阅读器（CBZ 与在线漫画统一体验）

struct MacComicReaderView: View {
    @Environment(ShuxiModel.self) private var life
    let source: MacComicSource

    @State private var archive: BookEpubStreamArchive?
    @State private var cbzEntries: [String] = []
    @State private var comicInfo: ComicInfo?
    @State private var cbzMarks: [BookBookmark] = []

    @State private var onlineTitle: MangaTitle?
    @State private var onlineInfo: MangaDetailInfo?
    @State private var onlineChapters: [MangaChapter] = []
    @State private var activeChapter: MangaChapter?

    @State private var count = 0
    @State private var page = 0 // 0-based
    @State private var scrubbing = false
    @State private var scrubPage: Double = 0
    @State private var scrubOrigin: Int?
    @State private var zoomScale: CGFloat = 1.0
    @State private var prefs = MacComicPrefs()

    @State private var loading = true
    @State private var failure: String?
    @State private var notice: String?
    @State private var chrome = true
    @State private var showingSidePanel = false
    @State private var showingOCRPanel = false
    @State private var bubbleOverlayEnabled = false
    @State private var bubblePopoverActive = false
    @State private var pageBubbles: [Int: [MacComicBubbleHit]] = [:]
    @State private var ocrInFlightPages: Set<Int> = []
    @State private var upscaleStatus = ComicUpscaleStatus.shared
    @State private var showingSettings = false
    @State private var coReadingQuestion: MacReadingQuestion?

    @State private var scrollRequestNonce = 0
    @State private var scrollTargetPage = 0
    @State private var suppressScrollPageSync = false
    @State private var visibleScrollPages: Set<Int> = []

    @State private var remoteCandidate: BookReadingState?
    @State private var backOriginPage: Int?
    @State private var startedAt = Date()
    @State private var lastInteractionAt = Date()
    @State private var clockPaused = false
    @State private var saveTask: Task<Void, Never>?
    @State private var noticeTask: Task<Void, Never>?

    private static let idleCutoff: TimeInterval = 5 * 60

    @State private var pageTick = 0
    @State private var loadGeneration = 0
    @State private var inFlightPages: Set<Int> = []
    @State private var failedPages: Set<Int> = []
    @State private var pageBackgrounds: [Int: ComicPageBackground] = [:]
    @State private var pageCache: NSCache<NSNumber, ShuxiImage> = {
        let c = NSCache<NSNumber, ShuxiImage>()
        c.countLimit = 28
        c.totalCostLimit = 220 * 1024 * 1024
        return c
    }()

    private var mangaStore: MangaNativeStore { life.books.mangaStore }

    private var currentPairs: [Int] {
        MacComicHelper.pairIndices(
            page: page, count: count, layout: prefs.layout,
            coverSingle: prefs.coverSingle, isWideSpread: isWide
        )
    }

    private var activeChapterIndex: Int? {
        guard let activeChapter else { return nil }
        return onlineChapters.firstIndex { $0.id == activeChapter.id }
    }

    private var prevChapter: MangaChapter? {
        guard let idx = activeChapterIndex, idx > 0 else { return nil }
        return onlineChapters[0..<idx].last { !$0.locked }
    }

    private var nextChapter: MangaChapter? {
        guard let idx = activeChapterIndex, idx + 1 < onlineChapters.count else { return nil }
        return onlineChapters[(idx + 1)...].first { !$0.locked }
    }

    private var isBookmarked: Bool {
        switch source {
        case .cbz:
            return cbzMarks.contains { $0.cfi == "cbz:\(page + 1)" }
        case .onlineManga(let m):
            guard let ch = activeChapter else { return false }
            let shelf = mangaStore.shelfById[m.id] ?? onlineTitle ?? m
            return shelf.marks?["\(ch.id)-\(page)"] != nil
        }
    }

    private var activeCBZConflict: BookReadingState? {
        guard case .cbz(let book) = source else { return nil }
        if let c = life.books.pendingConflict, c.bookId == book.id { return c.remote }
        return remoteCandidate
    }

    private var stageBackground: Color {
        if prefs.smartBackground, let bg = pageBackgrounds[page] {
            switch bg {
            case .solid(let c): return c
            case .verticalGradient(let arr): return arr.first ?? ComicPageBackground.defaultDark
            }
        }
        return ComicPageBackground.defaultDark
    }

    private var comicLanguageHint: String {
        switch source {
        case .cbz(let b): return b.language.isEmpty ? "ja" : b.language
        case .onlineManga(let m): return (MangaSourceLang(rawValue: m.lang) ?? .copy).ocrLanguageHint
        }
    }

    private var navHeadline: String {
        if let ch = activeChapter {
            return "\(source.displayTitle) · \(ch.title)"
        }
        return source.displayTitle
    }

    var body: some View {
        GeometryReader { geo in
            ZStack {
                stageBackground.ignoresSafeArea()

                MacComicInputMonitor(
                    enabled: !showingSidePanel && !showingOCRPanel && !showingSettings,
                    isScrollMode: prefs.layout == .scroll || zoomScale > 1.04,
                    onKey: handleKeyEvent,
                    onHorizontalSwipe: handleHorizontalSwipe,
                    onMagnify: { delta in
                        zoomScale = min(3.0, max(0.5, zoomScale * (1 + delta)))
                    }
                )
                .frame(width: 0, height: 0)

                if count > 0 {
                    comicStage(size: geo.size)
                } else if let failure {
                    failureOverlay(failure)
                } else {
                    VStack(spacing: 12) {
                        if case .cbz(let b) = source, let prog = life.books.downloadProgress[b.id], prog > 0.01 {
                            ProgressView(value: prog).frame(width: 240)
                            Text("正在下载漫画 \(Int((prog * 100).rounded()))%")
                                .font(.system(size: 13))
                                .foregroundStyle(.white.opacity(0.8))
                        } else {
                            ProgressView()
                            Text("正在打开漫画…")
                                .font(.system(size: 13))
                                .foregroundStyle(.white.opacity(0.8))
                        }
                    }
                    .frame(maxWidth: .infinity, maxHeight: .infinity)
                }

                VStack(spacing: 8) {
                    if let remote = activeCBZConflict {
                        cbzConflictBanner(remote, maxWidth: min(560, max(320, geo.size.width - 48)))
                            .padding(.top, 12)
                    }
                    Spacer()
                    if let notice, !notice.isEmpty {
                        Text(notice)
                            .font(.system(size: 12, weight: .medium))
                            .foregroundStyle(MacShuxiTheme.label)
                            .padding(.horizontal, 14)
                            .padding(.vertical, 7)
                            .background(.regularMaterial, in: Capsule())
                    }
                    if bubbleOverlayEnabled, count > 0 {
                        HStack(spacing: 10) {
                            if ocrInFlightPages.contains(page) {
                                ProgressView().controlSize(.mini)
                                Text("正在识别气泡…")
                            } else {
                                let hitCount = currentPairs.reduce(0) { $0 + (pageBubbles[$1]?.count ?? 0) }
                                Image(systemName: "captions.bubble.fill")
                                    .foregroundStyle(MacShuxiTheme.accentAdaptive)
                                Text(hitCount > 0 ? "点击琥珀框查词（\(hitCount) 处）" : "本页未检出气泡文字")
                            }
                            Divider().frame(height: 12)
                            Button("整页列表") {
                                withAnimation(.easeOut(duration: 0.16)) { showingOCRPanel = true }
                            }
                            .buttonStyle(.plain)
                            .foregroundStyle(MacShuxiTheme.accentAdaptive)
                            Button("退出") {
                                withAnimation(.easeOut(duration: 0.15)) { bubbleOverlayEnabled = false }
                            }
                            .buttonStyle(.plain)
                            .foregroundStyle(MacShuxiTheme.labelSecondary)
                        }
                        .font(.system(size: 11.5, weight: .medium))
                        .foregroundStyle(MacShuxiTheme.label)
                        .padding(.horizontal, 14)
                        .padding(.vertical, 6)
                        .background(.regularMaterial, in: Capsule())
                    }
                    if chrome, count > 0 {
                        bottomDock(width: min(620, max(320, geo.size.width - 64)))
                            .padding(.bottom, 14)
                    }
                }

                if showingSidePanel {
                    HStack(spacing: 0) {
                        sideDrawer
                            .frame(width: min(330, max(260, geo.size.width * 0.34)))
                            .background(.regularMaterial)
                        Spacer()
                    }
                    .transition(.move(edge: .leading))
                }

                if showingOCRPanel {
                    let ocrPages: [MacComicOCRPage] = currentPairs.compactMap { idx in
                        guard let img = pageCache.object(forKey: NSNumber(value: idx)) else { return nil }
                        return MacComicOCRPage(pageNumber: idx + 1, image: img)
                    }
                    let ocrKey = "\(activeChapter?.id ?? 0)-\(currentPairs.map(String.init).joined(separator: ","))-\(ocrPages.count)"
                    HStack(spacing: 0) {
                        Spacer()
                        MacComicOCRDrawer(
                            comicTitle: source.displayTitle,
                            pageLabel: ocrKey,
                            pages: ocrPages,
                            languageHint: {
                                switch source {
                                case .cbz(let b): return b.language.isEmpty ? "ja" : b.language
                                case .onlineManga(let m): return (MangaSourceLang(rawValue: m.lang) ?? .copy).ocrLanguageHint
                                }
                            }(),
                            onClose: {
                                withAnimation(.easeOut(duration: 0.16)) { showingOCRPanel = false }
                            },
                            onAskXiaoxia: { quote in
                                coReadingQuestion = MacReadingQuestion(
                                    bookId: max(0, source.storageKey),
                                    bookTitle: source.displayTitle,
                                    chapter: activeChapter?.title ?? "第 \(page + 1) 页",
                                    quote: quote,
                                    initialPrefill: "我在看漫画《\(source.displayTitle)》\(activeChapter.map { "「\($0.title)」" } ?? "第 \(page + 1) 页")，这句对白想问问你：\n「\(quote)」"
                                )
                            }
                        )
                        .frame(width: min(340, max(260, geo.size.width * 0.34)))
                        .background(.regularMaterial)
                    }
                    .transition(.move(edge: .trailing))
                }
            }
        }
        .preferredColorScheme(.dark)
        .navigationTitle(navHeadline)
        .toolbar { comicToolbar }
        .background { keyboardHooks }
        .sheet(item: $coReadingQuestion) { q in
            MacCoReadingSheet(question: q)
        }
        .task { await initialLoad() }
        .onChange(of: page) { _, next in handlePageChanged(next) }
        .onChange(of: bubbleOverlayEnabled) { _, enabled in
            if enabled {
                for idx in currentPairs { ensureBubbleOCR(idx) }
            } else {
                bubblePopoverActive = false
            }
        }
        .onChange(of: prefs.layout) { _, next in
            if next == .scroll {
                requestScrollToPage(page)
            }
        }
        .onReceive(NotificationCenter.default.publisher(for: .shuxiWillTerminateFlushReaders)) { _ in
            saveCurrentProgress()
        }
        .onReceive(NotificationCenter.default.publisher(for: NSApplication.didResignActiveNotification)) { _ in
            pauseReadingClock()
        }
        .onReceive(NotificationCenter.default.publisher(for: NSApplication.didBecomeActiveNotification)) { _ in
            resumeReadingClock()
        }
        .onReceive(NSWorkspace.shared.notificationCenter.publisher(for: NSWorkspace.willSleepNotification)) { _ in
            pauseReadingClock()
        }
        .onReceive(NSWorkspace.shared.notificationCenter.publisher(for: NSWorkspace.didWakeNotification)) { _ in
            resumeReadingClock()
        }
        .onDisappear { flushOnClose() }
    }

    // MARK: - 画面舞台

    @ViewBuilder
    private func comicStage(size: CGSize) -> some View {
        if prefs.layout == .scroll {
            ScrollViewReader { proxy in
                ScrollView(.vertical) {
                    LazyVStack(spacing: 0) {
                        ForEach(0..<count, id: \.self) { idx in
                            scrollPageImageView(index: idx, targetWidth: max(200, size.width * zoomScale))
                                .id(idx)
                                .onAppear {
                                    ensureDecoded(idx)
                                    ensureDecoded(idx + 1)
                                    ensureDecoded(idx + 2)
                                    visibleScrollPages.insert(idx)
                                    if !suppressScrollPageSync, let top = visibleScrollPages.min(), top != page {
                                        page = top
                                    }
                                }
                                .onDisappear {
                                    visibleScrollPages.remove(idx)
                                    if !suppressScrollPageSync, let top = visibleScrollPages.min(), top != page {
                                        page = top
                                    }
                                }
                        }
                        if let nextChapter {
                            Button {
                                Task { await switchOnlineChapter(to: nextChapter, atEnd: false) }
                            } label: {
                                Label("继续下一话：\(nextChapter.title)", systemImage: "arrow.right.circle.fill")
                                    .font(.system(size: 13.5, weight: .semibold))
                                    .foregroundStyle(Color(red: 22 / 255, green: 21 / 255, blue: 19 / 255))
                                    .padding(.horizontal, 18)
                                    .frame(height: 36)
                                    .background(Color.white.opacity(0.94), in: Capsule())
                            }
                            .buttonStyle(MacShuxiPressStyle())
                            .padding(.vertical, 28)
                        }
                    }
                    .frame(maxWidth: .infinity)
                }
                .onAppear {
                    if page > 0 {
                        performScrollJump(proxy: proxy, target: page)
                    }
                }
                .onChange(of: scrollRequestNonce) { _, _ in
                    performScrollJump(proxy: proxy, target: scrollTargetPage)
                }
            }
        } else {
            let indices = currentPairs
            // 日漫双页对开：[下一页(左) | 当前页(右)]，还原真实日本单行本翻阅方向。
            let ordered = (prefs.layout == .double && indices.count == 2) ? [indices[1], indices[0]] : indices
            ScrollView([.horizontal, .vertical], showsIndicators: zoomScale > 1.01) {
                HStack(spacing: prefs.layout == .double ? 4 : 0) {
                    ForEach(ordered, id: \.self) { idx in
                        let perPageWidth = ordered.count == 2 ? (size.width / 2 - 4) : size.width
                        pageImageView(
                            index: idx,
                            fitSize: CGSize(width: max(200, perPageWidth * zoomScale), height: max(200, size.height * zoomScale))
                        )
                    }
                }
                .frame(
                    minWidth: size.width,
                    minHeight: size.height,
                    alignment: .center
                )
            }
            .contentShape(Rectangle())
            .onTapGesture { location in
                lastInteractionAt = Date()
                // 放大看分镜或处于气泡查词交互态时禁止误触翻页，仅切换工具栏。
                guard zoomScale <= 1.05 && !bubbleOverlayEnabled && !bubblePopoverActive else {
                    withAnimation(.easeOut(duration: 0.15)) { chrome.toggle() }
                    return
                }
                let third = size.width / 3
                if location.x < third {
                    turn(delta: prefs.layout.isRightToLeft ? 1 : -1)
                } else if location.x > size.width - third {
                    turn(delta: prefs.layout.isRightToLeft ? -1 : 1)
                } else {
                    withAnimation(.easeOut(duration: 0.15)) { chrome.toggle() }
                }
            }
        }
    }

    private func requestScrollToPage(_ target: Int) {
        scrollTargetPage = min(max(0, target), max(0, count - 1))
        scrollRequestNonce &+= 1
    }

    private func performScrollJump(proxy: ScrollViewProxy, target: Int) {
        let clamped = min(max(0, target), max(0, count - 1))
        suppressScrollPageSync = true
        DispatchQueue.main.async {
            proxy.scrollTo(clamped, anchor: .top)
            DispatchQueue.main.asyncAfter(deadline: .now() + 0.18) {
                suppressScrollPageSync = false
            }
        }
    }

    /// 条漫模式专用渲染：按原图自然宽高比铺满目标宽度，不做死板高度裁剪。
    @ViewBuilder
    private func scrollPageImageView(index: Int, targetWidth: CGFloat) -> some View {
        let _ = pageTick
        if let img = pageCache.object(forKey: NSNumber(value: index)) {
            let ratio = img.size.height > 0 ? (img.size.width / img.size.height) : 0.7
            let displayWidth = min(targetWidth, max(targetWidth, img.size.width))
            let displayHeight = max(120, displayWidth / max(0.05, ratio))
            Image(nsImage: img)
                .resizable()
                .aspectRatio(contentMode: .fit)
                .overlay {
                    if bubbleOverlayEnabled, let hits = pageBubbles[index], !hits.isEmpty {
                        MacComicBubbleOverlayView(
                            hits: hits,
                            languageHint: comicLanguageHint,
                            pageLabel: "第 \(index + 1) 页",
                            onAskXiaoxia: { quote in
                                coReadingQuestion = MacReadingQuestion(
                                    bookId: max(0, source.storageKey),
                                    bookTitle: source.displayTitle,
                                    chapter: activeChapter?.title ?? "第 \(index + 1) 页",
                                    quote: quote,
                                    initialPrefill: "我在看漫画《\(source.displayTitle)》\(activeChapter.map { "「\($0.title)」" } ?? "第 \(index + 1) 页")，这句对白想问问你：\n「\(quote)」"
                                )
                            },
                            onOpenDrawer: {
                                withAnimation(.easeOut(duration: 0.16)) {
                                    showingOCRPanel = true
                                    showingSidePanel = false
                                }
                            },
                            onPopoverChange: { active in
                                bubblePopoverActive = active
                            }
                        )
                    }
                }
                .frame(width: displayWidth, height: displayHeight)
        } else if failedPages.contains(index) {
            VStack(spacing: 10) {
                Image(systemName: "photo.badge.exclamationmark")
                    .font(.system(size: 28, weight: .light))
                    .foregroundStyle(.white.opacity(0.65))
                Text("第 \(index + 1) 页加载失败")
                    .font(.system(size: 13))
                    .foregroundStyle(.white.opacity(0.75))
                Button("重试") {
                    failedPages.remove(index)
                    ensureDecoded(index)
                }
                .controlSize(.small)
            }
            .frame(width: min(360, targetWidth), height: 420)
        } else {
            VStack(spacing: 8) {
                ProgressView()
                Text("第 \(index + 1) 页")
                    .font(.system(size: 11, design: .monospaced))
                    .foregroundStyle(.white.opacity(0.6))
            }
            .frame(width: min(360, targetWidth), height: 480)
            .onAppear { ensureDecoded(index) }
        }
    }

    @ViewBuilder
    private func pageImageView(index: Int, fitSize: CGSize) -> some View {
        let _ = pageTick
        if let img = pageCache.object(forKey: NSNumber(value: index)) {
            Image(nsImage: img)
                .resizable()
                .aspectRatio(contentMode: .fit)
                .overlay {
                    if bubbleOverlayEnabled, let hits = pageBubbles[index], !hits.isEmpty {
                        MacComicBubbleOverlayView(
                            hits: hits,
                            languageHint: comicLanguageHint,
                            pageLabel: "第 \(index + 1) 页",
                            onAskXiaoxia: { quote in
                                coReadingQuestion = MacReadingQuestion(
                                    bookId: max(0, source.storageKey),
                                    bookTitle: source.displayTitle,
                                    chapter: activeChapter?.title ?? "第 \(index + 1) 页",
                                    quote: quote,
                                    initialPrefill: "我在看漫画《\(source.displayTitle)》\(activeChapter.map { "「\($0.title)」" } ?? "第 \(index + 1) 页")，这句对白想问问你：\n「\(quote)」"
                                )
                            },
                            onOpenDrawer: {
                                withAnimation(.easeOut(duration: 0.16)) {
                                    showingOCRPanel = true
                                    showingSidePanel = false
                                }
                            },
                            onPopoverChange: { active in
                                bubblePopoverActive = active
                            }
                        )
                    }
                }
                .frame(maxWidth: fitSize.width, maxHeight: fitSize.height)
        } else if failedPages.contains(index) {
            VStack(spacing: 10) {
                Image(systemName: "photo.badge.exclamationmark")
                    .font(.system(size: 28, weight: .light))
                    .foregroundStyle(.white.opacity(0.65))
                Text("第 \(index + 1) 页加载失败")
                    .font(.system(size: 13))
                    .foregroundStyle(.white.opacity(0.75))
                Button("重试") {
                    failedPages.remove(index)
                    ensureDecoded(index)
                }
                .controlSize(.small)
            }
            .frame(width: min(360, fitSize.width), height: min(480, fitSize.height))
        } else {
            VStack(spacing: 8) {
                ProgressView()
                Text("第 \(index + 1) 页")
                    .font(.system(size: 11, design: .monospaced))
                    .foregroundStyle(.white.opacity(0.6))
            }
            .frame(width: min(360, fitSize.width), height: min(480, fitSize.height))
            .onAppear { ensureDecoded(index) }
        }
    }

    // MARK: - 快捷键与工具栏

    private var keyboardHooks: some View {
        Group {
            Button("") { zoomScale = min(3.0, zoomScale * 1.15) }.keyboardShortcut("+", modifiers: [.command])
            Button("") { zoomScale = min(3.0, zoomScale * 1.15) }.keyboardShortcut("=", modifiers: [.command])
            Button("") { zoomScale = max(0.5, zoomScale / 1.15) }.keyboardShortcut("-", modifiers: [.command])
            Button("") { zoomScale = 1.0 }.keyboardShortcut("0", modifiers: [.command])
            Button("") { toggleBookmark() }.keyboardShortcut("d", modifiers: [.command])
            Button("") {
                if let origin = backOriginPage {
                    backOriginPage = nil
                    jumpToPage(origin, recordBack: false)
                }
            }.keyboardShortcut("[", modifiers: [.command])
            Button("") {
                if showingOCRPanel { showingOCRPanel = false }
                else if bubbleOverlayEnabled { bubbleOverlayEnabled = false }
                else if showingSidePanel { showingSidePanel = false }
                else if showingSettings { showingSettings = false }
            }.keyboardShortcut(.escape, modifiers: [])
            Button("") {
                withAnimation(.easeOut(duration: 0.16)) { bubbleOverlayEnabled.toggle() }
            }.keyboardShortcut("o", modifiers: [.command])
            Button("") {
                withAnimation(.easeOut(duration: 0.16)) { showingOCRPanel.toggle() }
            }.keyboardShortcut("o", modifiers: [.command, .shift])
        }
        .labelsHidden()
        .opacity(0)
        .frame(width: 0, height: 0)
        .allowsHitTesting(false)
    }

    @ToolbarContentBuilder
    private var comicToolbar: some ToolbarContent {
        ToolbarItemGroup(placement: .navigation) {
            Button {
                flushOnClose()
                life.books.activeReader = nil
            } label: {
                Label("书架", systemImage: "chevron.left")
            }
            if let origin = backOriginPage {
                Button {
                    backOriginPage = nil
                    jumpToPage(origin, recordBack: false)
                } label: {
                    Label("返回第 \(origin + 1) 页", systemImage: "arrow.uturn.backward")
                }
            }
        }
        ToolbarItemGroup(placement: .primaryAction) {
            Button {
                withAnimation(.easeOut(duration: 0.16)) { showingSidePanel.toggle() }
            } label: {
                Label(onlineTitle == nil ? "书签" : "章节与书签", systemImage: "list.bullet")
            }

            if let m = onlineTitle {
                let pinned = (mangaStore.shelfById[m.id]?.pinned ?? m.pinned) == true
                Button {
                    mangaStore.togglePin(book: m, client: life.client)
                    life.refreshMangaShelfFromLocalStore()
                    showNotice(pinned ? "已取消固定书架" : "已固定到书架")
                } label: {
                    Label(pinned ? "已在书架" : "加入书架", systemImage: pinned ? "star.fill" : "star")
                }
            }

            Menu {
                Button {
                    withAnimation(.easeOut(duration: 0.16)) {
                        bubbleOverlayEnabled.toggle()
                    }
                } label: {
                    Label(bubbleOverlayEnabled ? "关闭气泡直点查词" : "气泡直点查词", systemImage: bubbleOverlayEnabled ? "checkmark.circle.fill" : "captions.bubble")
                }
                Button {
                    withAnimation(.easeOut(duration: 0.16)) {
                        showingOCRPanel.toggle()
                        if showingOCRPanel { showingSidePanel = false }
                    }
                } label: {
                    Label(showingOCRPanel ? "关闭整页识字列表" : "整页识字列表", systemImage: "text.alignleft")
                }
            } label: {
                Label("识字查词", systemImage: (bubbleOverlayEnabled || showingOCRPanel) ? "text.viewfinder" : "text.viewfinder")
            } primaryAction: {
                withAnimation(.easeOut(duration: 0.16)) {
                    bubbleOverlayEnabled.toggle()
                }
            }
            .disabled(count == 0)
            .help("轻点开启气泡查词（⌘O），长按或点箭头可打开整页识字列表（⌘⇧O）")

            Button {
                toggleBookmark()
            } label: {
                Label("书签", systemImage: isBookmarked ? "bookmark.fill" : "bookmark")
            }
            .disabled(count == 0)

            Button {
                showingSettings.toggle()
            } label: {
                Label("阅读选项", systemImage: "slider.horizontal.3")
            }
            .popover(isPresented: $showingSettings, arrowEdge: .bottom) {
                optionsPopover
            }
        }
    }

    private var optionsPopover: some View {
        VStack(alignment: .leading, spacing: 14) {
            VStack(alignment: .leading, spacing: 8) {
                Text("翻页方式")
                    .font(.system(size: 11.5, weight: .semibold))
                    .foregroundStyle(MacShuxiTheme.labelSecondary)
                Picker("", selection: $prefs.layout) {
                    ForEach(MacComicLayout.allCases) { mode in
                        Text(mode.label).tag(mode)
                    }
                }
                .pickerStyle(.segmented)
                .labelsHidden()
                .onChange(of: prefs.layout) { _, _ in prefs.save(storageKey: source.storageKey) }
            }

            if prefs.layout == .double {
                Toggle("双页封面独立成页", isOn: $prefs.coverSingle)
                    .font(.system(size: 12.5))
                    .onChange(of: prefs.coverSingle) { _, _ in prefs.save(storageKey: source.storageKey) }
            }

            Divider().opacity(0.28)

            VStack(alignment: .leading, spacing: 10) {
                Toggle("自动裁边", isOn: $prefs.cropBorders)
                    .font(.system(size: 12.5))
                    .onChange(of: prefs.cropBorders) { _, _ in
                        prefs.save(storageKey: source.storageKey)
                        invalidatePages()
                    }

                Toggle("背景跟随画面", isOn: $prefs.smartBackground)
                    .font(.system(size: 12.5))
                    .onChange(of: prefs.smartBackground) { _, _ in prefs.save(storageKey: source.storageKey) }

                if upscaleStatus.isSelectedInstalled {
                    HStack {
                        Toggle("画面高清增强", isOn: $upscaleStatus.enabled)
                            .font(.system(size: 12.5))
                            .onChange(of: upscaleStatus.enabled) { _, _ in
                                invalidatePages()
                            }
                        Spacer()
                        Button("释放空间", role: .destructive) {
                            Task {
                                await upscaleStatus.removeInstalled()
                                invalidatePages()
                            }
                        }
                        .font(.system(size: 11))
                        .buttonStyle(.plain)
                        .foregroundStyle(MacShuxiTheme.labelSecondary)
                    }
                } else {
                    HStack {
                        VStack(alignment: .leading, spacing: 2) {
                            Text("画面高清增强")
                                .font(.system(size: 12.5))
                            Text("锐化低清漫画分镜")
                                .font(.system(size: 10.5))
                                .foregroundStyle(MacShuxiTheme.labelSecondary)
                        }
                        Spacer()
                        if upscaleStatus.downloading {
                            ProgressView().controlSize(.small)
                        } else {
                            Button("开启") {
                                Task {
                                    await upscaleStatus.downloadBuiltInWaifu2x()
                                    if upscaleStatus.enabled { invalidatePages() }
                                }
                            }
                            .controlSize(.small)
                        }
                    }
                }
                if !upscaleStatus.statusText.isEmpty {
                    Text(upscaleStatus.statusText)
                        .font(.system(size: 11))
                        .foregroundStyle(MacShuxiTheme.labelSecondary)
                }
            }

            Divider().opacity(0.28)

            HStack {
                Text("缩放")
                    .font(.system(size: 12, weight: .medium))
                    .foregroundStyle(MacShuxiTheme.labelSecondary)
                Spacer()
                Button("-") { zoomScale = max(0.5, zoomScale / 1.15) }.frame(width: 28)
                Button("\(Int((zoomScale * 100).rounded()))%") { zoomScale = 1.0 }
                    .buttonStyle(.plain)
                    .font(.system(size: 12, design: .monospaced))
                Button("+") { zoomScale = min(3.0, zoomScale * 1.15) }.frame(width: 28)
            }

            if onlineTitle != nil {
                Divider().opacity(0.28)
                HStack {
                    Text("自动离线后续话")
                        .font(.system(size: 12, weight: .medium))
                        .foregroundStyle(MacShuxiTheme.labelSecondary)
                    Spacer()
                    Picker("", selection: Binding(
                        get: { mangaStore.autoDownloadAhead },
                        set: { mangaStore.autoDownloadAhead = $0 }
                    )) {
                        Text("关闭").tag(0)
                        Text("后 1 话").tag(1)
                        Text("后 3 话").tag(3)
                    }
                    .pickerStyle(.segmented)
                    .labelsHidden()
                    .frame(width: 170)
                }
            }
        }
        .padding(16)
        .frame(width: 316)
    }

    private func bottomDock(width: CGFloat) -> some View {
        let activePage = scrubbing ? min(max(0, Int(scrubPage.rounded())), max(0, count - 1)) : page
        let rangeLabel: String = {
            if scrubbing { return "\(activePage + 1) / \(count)" }
            return pageRangeText
        }()
        return HStack(spacing: 12) {
            if let prev = prevChapter {
                Button {
                    Task { await switchOnlineChapter(to: prev, atEnd: true) }
                } label: {
                    Image(systemName: "backward.end")
                        .font(.system(size: 11.5, weight: .semibold))
                        .frame(width: 24, height: 24)
                        .contentShape(Rectangle())
                }
                .buttonStyle(.plain)
                .help("上一话：\(prev.title)")
            }

            Text(rangeLabel)
                .font(.system(size: 11.5, weight: .semibold, design: .monospaced))
                .foregroundStyle(.white.opacity(0.92))
                .frame(minWidth: 66, alignment: .leading)

            if count > 1 {
                MacSlimScrubber(
                    value: Binding(
                        get: { scrubbing ? scrubPage : Double(page) },
                        set: { scrubPage = $0 }
                    ),
                    range: 0...Double(max(1, count - 1)),
                    isRTL: prefs.layout.isRightToLeft,
                    trackColor: Color.white.opacity(0.20),
                    fillColor: MacShuxiTheme.accentAdaptive,
                    thumbColor: Color(white: 0.96),
                    onEditingChanged: { editing in
                        if editing {
                            scrubOrigin = page
                            scrubPage = Double(page)
                            scrubbing = true
                        } else if scrubbing {
                            scrubbing = false
                            let target = min(max(0, Int(scrubPage.rounded())), max(0, count - 1))
                            if let origin = scrubOrigin, abs(origin - target) >= 2 {
                                backOriginPage = origin
                            }
                            scrubOrigin = nil
                            jumpToPage(target, recordBack: false)
                        }
                    }
                )
            }

            if let ch = activeChapter {
                Text(ch.title)
                    .font(.system(size: 11))
                    .foregroundStyle(.white.opacity(0.58))
                    .lineLimit(1)
                    .frame(maxWidth: 110, alignment: .trailing)
            } else {
                Text(prefs.layout.label)
                    .font(.system(size: 11))
                    .foregroundStyle(.white.opacity(0.55))
            }

            if let next = nextChapter {
                Button {
                    Task { await switchOnlineChapter(to: next, atEnd: false) }
                } label: {
                    Image(systemName: "forward.end")
                        .font(.system(size: 11.5, weight: .semibold))
                        .frame(width: 24, height: 24)
                        .contentShape(Rectangle())
                }
                .buttonStyle(.plain)
                .help("下一话：\(next.title)")
            }
        }
        .foregroundStyle(.white.opacity(0.84))
        .padding(.horizontal, 16)
        .padding(.vertical, 7)
        .frame(width: min(560, width))
        .background(.regularMaterial, in: Capsule())
        .overlay(Capsule().strokeBorder(Color.white.opacity(0.12), lineWidth: 0.5))
    }

    private var pageRangeText: String {
        let pairs = currentPairs
        if pairs.count == 2 {
            return "\(pairs[0] + 1)-\(pairs[1] + 1) / \(count)"
        }
        return "\(page + 1) / \(count)"
    }

    // MARK: - 侧栏（章节、离线下载与书签）

    private var sideDrawer: some View {
        VStack(alignment: .leading, spacing: 0) {
            VStack(alignment: .leading, spacing: 4) {
                Text(source.displayTitle)
                    .font(.system(size: 15, weight: .semibold))
                    .lineLimit(2)
                if let info = onlineInfo {
                    let meta = [info.author ?? "", info.statusLabel].filter { !$0.isEmpty }.joined(separator: " · ")
                    if !meta.isEmpty {
                        Text(meta)
                            .font(.system(size: 11.5))
                            .foregroundStyle(MacShuxiTheme.labelSecondary)
                    }
                    if let desc = info.description, !desc.isEmpty {
                        Text(desc)
                            .font(.system(size: 11.5))
                            .foregroundStyle(MacShuxiTheme.labelSecondary)
                            .lineLimit(3)
                    }
                } else if let info = comicInfo {
                    let meta = [info.series ?? "", info.writer ?? ""].filter { !$0.isEmpty }.joined(separator: " · ")
                    if !meta.isEmpty {
                        Text(meta)
                            .font(.system(size: 11.5))
                            .foregroundStyle(MacShuxiTheme.labelSecondary)
                    }
                }
            }
            .padding(14)
            Divider().opacity(0.35)
            ScrollView {
                LazyVStack(alignment: .leading, spacing: 6) {
                    if let m = onlineTitle {
                        let shelf = mangaStore.shelfById[m.id] ?? m
                        let marks = (shelf.marks ?? [:]).values.sorted { $0.at > $1.at }
                        if !marks.isEmpty {
                            sectionHeader("书签")
                            ForEach(Array(marks.enumerated()), id: \.offset) { _, mk in
                                Button {
                                    showingSidePanel = false
                                    if let target = mk.chapter.resolve(in: onlineChapters) {
                                        if target.id != activeChapter?.id {
                                            Task { await switchOnlineChapter(to: target, atEnd: false, explicitPage: mk.page) }
                                        } else {
                                            jumpToPage(mk.page, recordBack: true)
                                        }
                                    }
                                } label: {
                                    HStack {
                                        Text(mk.chapter.title.isEmpty ? "第 \(mk.page + 1) 页" : mk.chapter.title)
                                            .font(.system(size: 12.5))
                                            .lineLimit(1)
                                        Spacer()
                                        Text("\(mk.page + 1)/\(max(1, mk.count))")
                                            .font(.system(size: 11, design: .monospaced))
                                            .foregroundStyle(MacShuxiTheme.labelSecondary)
                                    }
                                    .padding(.horizontal, 14)
                                    .padding(.vertical, 6)
                                }
                                .buttonStyle(.plain)
                            }
                            Divider().opacity(0.25).padding(.vertical, 4)
                        }
                        sectionHeader("全部章节（\(onlineChapters.count)）")
                        ForEach(onlineChapters) { ch in
                            onlineChapterRow(book: m, chapter: ch)
                        }
                    } else {
                        sectionHeader("书签")
                        if cbzMarks.isEmpty {
                            Text("按 ⌘D 为当前页添加书签")
                                .font(.system(size: 12.5))
                                .foregroundStyle(MacShuxiTheme.labelSecondary)
                                .padding(.horizontal, 14)
                                .padding(.vertical, 8)
                        } else {
                            ForEach(cbzMarks.sorted { $0.fraction < $1.fraction }) { mark in
                                if let p = MacComicHelper.pageFromCFI(mark.cfi), p >= 1, p <= count {
                                    Button {
                                        jumpToPage(p - 1, recordBack: true)
                                        showingSidePanel = false
                                    } label: {
                                        HStack {
                                            Text(mark.chapterTitle.isEmpty ? "第 \(p) 页" : mark.chapterTitle)
                                                .font(.system(size: 13))
                                            Spacer()
                                            Text("\(p) / \(count)")
                                                .font(.system(size: 11, design: .monospaced))
                                                .foregroundStyle(MacShuxiTheme.labelSecondary)
                                        }
                                        .padding(.horizontal, 14)
                                        .padding(.vertical, 7)
                                    }
                                    .buttonStyle(.plain)
                                }
                            }
                        }
                    }
                }
                .padding(.vertical, 8)
            }
        }
    }

    private func sectionHeader(_ title: String) -> some View {
        Text(title)
            .font(.system(size: 11, weight: .semibold))
            .foregroundStyle(MacShuxiTheme.labelSecondary)
            .padding(.horizontal, 14)
            .padding(.top, 6)
    }

    private func onlineChapterRow(book: MangaTitle, chapter: MangaChapter) -> some View {
        let key = "\(book.id)/\(chapter.id)"
        let rec = mangaStore.downloads[key]
        let isDownloading = mangaStore.activeDownloads.contains(key)
        let isActive = chapter.id == activeChapter?.id
        return HStack(spacing: 8) {
            Button {
                showingSidePanel = false
                if !isActive {
                    let shelf = mangaStore.shelfById[book.id] ?? book
                    Task { await switchOnlineChapter(to: chapter, atEnd: false, explicitPage: shelf.startPage(for: chapter)) }
                }
            } label: {
                HStack(spacing: 6) {
                    Text(chapter.title)
                        .font(.system(size: 12.5, weight: isActive ? .semibold : .regular))
                        .foregroundStyle(isActive ? MacShuxiTheme.accentAdaptive : (chapter.locked ? MacShuxiTheme.labelSecondary : MacShuxiTheme.label))
                        .lineLimit(1)
                    Spacer()
                    if chapter.locked {
                        Image(systemName: "lock.fill")
                            .font(.system(size: 10))
                            .foregroundStyle(MacShuxiTheme.labelSecondary)
                    } else if let rec, rec.isComplete {
                        Image(systemName: "arrow.down.circle.fill")
                            .font(.system(size: 12))
                            .foregroundStyle(MacShuxiTheme.accentAdaptive)
                    } else if isDownloading, let rec, rec.totalPages > 0 {
                        Text("\(rec.savedPages)/\(rec.totalPages)")
                            .font(.system(size: 10, design: .monospaced))
                            .foregroundStyle(MacShuxiTheme.labelSecondary)
                    }
                }
                .contentShape(Rectangle())
            }
            .buttonStyle(.plain)
            .disabled(chapter.locked)

            if !chapter.locked, let client = life.client {
                if isDownloading {
                    Button {
                        mangaStore.pauseDownload(bookId: book.id, chapterId: chapter.id)
                    } label: {
                        Image(systemName: "pause.circle")
                    }
                    .buttonStyle(.plain)
                    .help("暂停离线下载")
                } else if rec?.isComplete == true {
                    Button {
                        mangaStore.deleteDownload(bookId: book.id, chapterId: chapter.id)
                    } label: {
                        Image(systemName: "trash")
                            .font(.system(size: 11))
                            .foregroundStyle(MacShuxiTheme.labelSecondary)
                    }
                    .buttonStyle(.plain)
                    .help("删除本话离线缓存")
                } else {
                    Button {
                        mangaStore.startDownload(book: book, chapter: chapter, client: client)
                    } label: {
                        Image(systemName: "arrow.down.circle")
                            .font(.system(size: 12))
                    }
                    .buttonStyle(.plain)
                    .help("离线保存本话")
                }
            }
        }
        .padding(.horizontal, 14)
        .padding(.vertical, 6)
    }

    private func cbzConflictBanner(_ remote: BookReadingState, maxWidth: CGFloat) -> some View {
        let targetPage = MacComicHelper.pageFromCFI(remote.cfi)
        let detail = targetPage.map { "另一台设备翻到了第 \($0) 页，要跳过去吗？" } ?? "要跳到另一台设备的位置吗？"
        return HStack(spacing: 12) {
            Image(systemName: "arrow.triangle.2.circlepath")
                .foregroundStyle(MacShuxiTheme.accentAdaptive)
            VStack(alignment: .leading, spacing: 2) {
                Text("另一台设备读到了别处")
                    .font(.system(size: 13, weight: .semibold))
                Text(detail)
                    .font(.system(size: 12))
                    .foregroundStyle(MacShuxiTheme.labelSecondary)
            }
            Spacer()
            Button("留在这里") { stayHereCBZ() }
                .buttonStyle(.bordered)
            Button { jumpToRemoteCBZ(remote) } label: {
                Text("跳过去")
                    .font(.system(size: 12, weight: .semibold))
                    .foregroundStyle(MacShuxiTheme.primaryButtonFg)
                    .padding(.horizontal, 12)
                    .padding(.vertical, 5)
                    .background(MacShuxiTheme.primaryButtonBg, in: Capsule())
            }
            .buttonStyle(.plain)
        }
        .padding(.horizontal, 14)
        .padding(.vertical, 10)
        .frame(maxWidth: maxWidth)
        .background(.regularMaterial, in: RoundedRectangle(cornerRadius: 14, style: .continuous))
        .padding(.horizontal, 24)
    }

    private func failureOverlay(_ text: String) -> some View {
        VStack(spacing: 14) {
            Image(systemName: "book.pages")
                .font(.system(size: 34, weight: .light))
                .foregroundStyle(.white.opacity(0.75))
            Text("暂时打不开这部漫画")
                .font(.system(size: 18, weight: .semibold))
                .foregroundStyle(.white)
            Text(text)
                .font(.system(size: 13))
                .foregroundStyle(.white.opacity(0.72))
                .multilineTextAlignment(.center)
                .frame(maxWidth: 420)
            HStack(spacing: 10) {
                Button("重试") { Task { await initialLoad() } }
                if case .cbz(let book) = source, book.id > 0, life.client != nil {
                    Button("重新下载") {
                        life.books.local.deleteLocal(bookId: book.id, ext: book.readerExt)
                        Task { await initialLoad() }
                    }
                }
                Button("回书架") { life.books.activeReader = nil }
            }
        }
        .frame(maxWidth: .infinity, maxHeight: .infinity)
    }

    // MARK: - 键盘、翻页与解码管线

    private func handleKeyEvent(_ event: NSEvent) -> Bool {
        if event.modifierFlags.contains(.command) { return false }
        switch event.keyCode {
        case 123: // Left
            turn(delta: prefs.layout.isRightToLeft ? 1 : -1)
            return true
        case 124: // Right
            turn(delta: prefs.layout.isRightToLeft ? -1 : 1)
            return true
        case 49: // Space / Shift+Space
            turn(delta: event.modifierFlags.contains(.shift) ? -1 : 1)
            return true
        case 116: // PageUp
            turn(delta: -1)
            return true
        case 121: // PageDown
            turn(delta: 1)
            return true
        default:
            return false
        }
    }

    private func handleHorizontalSwipe(_ fingerDeltaX: CGFloat) {
        // 手指向右滑 (fingerDeltaX > 0) 在右翻日漫中等于「下一页」，左开中等于「上一页」。
        let swipeRight = fingerDeltaX > 0
        let delta: Int
        if prefs.layout.isRightToLeft {
            delta = swipeRight ? 1 : -1
        } else {
            delta = swipeRight ? -1 : 1
        }
        turn(delta: delta)
    }

    private func turn(delta: Int) {
        guard count > 0 else { return }
        if prefs.layout == .double {
            let cur = currentPairs
            let next = delta > 0 ? (cur.max() ?? page) + 1 : (cur.min() ?? page) - 1
            if (0..<count).contains(next) {
                jumpToPage(next, recordBack: false)
            } else if delta > 0, let nxt = nextChapter {
                Task { await switchOnlineChapter(to: nxt, atEnd: false) }
            } else if delta < 0, let prev = prevChapter {
                Task { await switchOnlineChapter(to: prev, atEnd: true) }
            }
            return
        }
        let next = page + delta
        if (0..<count).contains(next) {
            jumpToPage(next, recordBack: false)
        } else if delta > 0, let nxt = nextChapter {
            Task { await switchOnlineChapter(to: nxt, atEnd: false) }
        } else if delta < 0, let prev = prevChapter {
            Task { await switchOnlineChapter(to: prev, atEnd: true) }
        }
    }

    private func jumpToPage(_ target: Int, recordBack: Bool) {
        let clamped = min(max(0, target), max(0, count - 1))
        if recordBack && abs(clamped - page) >= 2 {
            backOriginPage = page
        }
        page = clamped
        lastInteractionAt = Date()
        ensureDecoded(clamped)
        if prefs.layout == .scroll {
            requestScrollToPage(clamped)
        }
    }

    private func handlePageChanged(_ newPage: Int) {
        lastInteractionAt = Date()
        for d in -1...3 { ensureDecoded(newPage + d) }
        if bubbleOverlayEnabled {
            for idx in currentPairs { ensureBubbleOCR(idx) }
        }
        // 临近话末提前预热下一话前两页
        if newPage >= count - 3, let nxt = nextChapter, let m = onlineTitle, let client = life.client {
            Task {
                if let cnt = try? await mangaStore.fetchPageCount(client: client, bookId: m.id, chapterId: nxt.id), cnt > 0 {
                    for p in 0..<min(2, cnt) {
                        _ = try? await mangaStore.loadPageData(client: client, bookId: m.id, chapterId: nxt.id, pageIndex: p)
                    }
                }
            }
        }
        scheduleSave()
    }

    private func isWide(_ idx: Int) -> Bool {
        guard let img = pageCache.object(forKey: NSNumber(value: idx)) else { return false }
        return img.size.width > img.size.height * 1.15
    }

    private func invalidatePages() {
        loadGeneration &+= 1
        inFlightPages.removeAll()
        failedPages.removeAll()
        pageCache.removeAllObjects()
        pageBackgrounds.removeAll()
        pageBubbles.removeAll()
        ocrInFlightPages.removeAll()
        pageTick &+= 1
        for d in -1...2 { ensureDecoded(page + d) }
    }

    private func ensureBubbleOCR(_ idx: Int) {
        guard bubbleOverlayEnabled, idx >= 0, idx < count,
              pageBubbles[idx] == nil, !ocrInFlightPages.contains(idx),
              let img = pageCache.object(forKey: NSNumber(value: idx)) else { return }
        let generation = loadGeneration
        let langHint = comicLanguageHint
        ocrInFlightPages.insert(idx)
        Task {
            let hits = await MacComicBubbleOCR.recognize(image: img, languageHint: langHint)
            guard loadGeneration == generation else { return }
            ocrInFlightPages.remove(idx)
            pageBubbles[idx] = hits
            pageTick &+= 1
        }
    }

    private func ensureDecoded(_ idx: Int) {
        guard idx >= 0, idx < count,
              pageCache.object(forKey: NSNumber(value: idx)) == nil,
              !inFlightPages.contains(idx), !failedPages.contains(idx) else { return }
        let generation = loadGeneration
        inFlightPages.insert(idx)

        let entryName = idx < cbzEntries.count ? cbzEntries[idx] : nil
        let curArchive = archive
        let mId = onlineTitle?.id
        let chId = activeChapter?.id
        let client = life.client
        let crop = prefs.cropBorders
        let shouldUpscale = upscaleStatus.enabled && upscaleStatus.isSelectedInstalled
        let upscaleModel = upscaleStatus.selectedModelFile
        let store = mangaStore
        let maxPx: CGFloat = 2600

        Task {
            let rawData: Data?
            if let curArchive, let entryName {
                rawData = await Task.detached(priority: .userInitiated) {
                    curArchive.readEntry(named: entryName)
                }.value
            } else if let mId, let chId {
                rawData = try? await store.loadPageData(client: client, bookId: mId, chapterId: chId, pageIndex: idx)
            } else {
                rawData = nil
            }

            guard let data = rawData else {
                if loadGeneration == generation {
                    inFlightPages.remove(idx)
                    failedPages.insert(idx)
                }
                return
            }

            let decoded = await Task.detached(priority: .userInitiated) {
                guard var img = ComicDownsampler.decode(data: data, maxPixelDimension: maxPx) else { return nil as ShuxiImage? }
                if crop { img = ComicBorderCropper.crop(img) }
                return img
            }.value

            guard var img = decoded else {
                if loadGeneration == generation {
                    inFlightPages.remove(idx)
                    failedPages.insert(idx)
                }
                return
            }
            if shouldUpscale,
               let upscaled = await ComicUpscaleModelManager.shared.upscaleIfNeeded(img, modelFileName: upscaleModel) {
                img = upscaled
            }
            let bg = await Task.detached(priority: .utility) {
                ComicPageBackground.choose(for: img, isLandscape: true)
            }.value

            guard loadGeneration == generation, idx < count else { return }
            pageCache.setObject(img, forKey: NSNumber(value: idx), cost: img.shuxiEstimatedMemoryCost)
            pageBackgrounds[idx] = bg
            inFlightPages.remove(idx)
            pageTick &+= 1
            if bubbleOverlayEnabled && currentPairs.contains(idx) {
                ensureBubbleOCR(idx)
            }
        }
    }

    // MARK: - 加载与跨端同步

    private func initialLoad() async {
        loading = true
        failure = nil
        prefs = MacComicPrefs.load(storageKey: source.storageKey)
        let now = Date()
        startedAt = now
        lastInteractionAt = now
        clockPaused = false
        visibleScrollPages.removeAll()
        await upscaleStatus.refresh()

        switch source {
        case .cbz(let book):
            do {
                let localEnv = life.localBookReading(book)
                cbzMarks = localEnv.bookmarks
                let url = try await life.ensureBookLocal(book)
                guard let arc = BookEpubStreamArchive.open(fileURL: url) else {
                    throw BookLocalError.badSignature("cbz")
                }
                let sorted = MacComicHelper.sortedImageEntries(from: arc.entryList)
                guard !sorted.isEmpty else { throw BookLocalError.badSignature("cbz") }
                let info = ComicInfo.load(from: arc)
                comicInfo = info
                if UserDefaults.standard.data(forKey: "hk.mac.comic.prefs.\(book.id)") == nil,
                   let info, info.manga == .no {
                    prefs.layout = .ltr
                }
                archive = arc
                cbzEntries = sorted
                count = sorted.count
                let savedOneBased = MacComicHelper.pageFromCFI(localEnv.state.cfi)
                    ?? (localEnv.state.fraction > 0 ? max(1, Int((localEnv.state.fraction * Double(sorted.count)).rounded())) : 1)
                page = min(max(0, savedOneBased - 1), sorted.count - 1)
                loading = false
                if prefs.layout == .scroll { requestScrollToPage(page) }
                for d in -1...3 { ensureDecoded(page + d) }
                if book.id > 0 {
                    Task { await refreshRemoteCBZ(book: book, before: localEnv.state) }
                }
            } catch {
                loading = false
                failure = error.localizedDescription
            }

        case .onlineManga(let manga):
            onlineTitle = mangaStore.shelfById[manga.id] ?? manga
            guard let client = life.client else {
                // 纯离线兜底：若本机已有离线章节仍可读
                let offline = mangaStore.downloadedChapters(for: manga.id).map(\.chapter).sorted { $0.id < $1.id }
                guard let first = offline.first else {
                    loading = false
                    failure = "当前离线，且这部漫画尚未缓存离线章节"
                    return
                }
                onlineChapters = offline
                await switchOnlineChapter(to: first, atEnd: false, explicitPage: onlineTitle?.startPage(for: first))
                loading = false
                return
            }
            do {
                async let infoTask: MangaDetailInfo? = try? await mangaStore.fetchInfo(client: client, bookId: manga.id)
                let chapters = try await mangaStore.fetchChapters(client: client, bookId: manga.id)
                onlineInfo = await infoTask
                onlineChapters = chapters
                guard !chapters.isEmpty else {
                    loading = false
                    failure = "这部漫画目前没有可阅读的章节"
                    return
                }
                let shelf = mangaStore.shelfById[manga.id] ?? manga
                let resumeChapter = shelf.progress?.chapter.resolve(in: chapters)
                    ?? chapters.first { !$0.locked }
                    ?? chapters[0]
                let startPage = shelf.startPage(for: resumeChapter)
                await switchOnlineChapter(to: resumeChapter, atEnd: false, explicitPage: startPage)
                loading = false
            } catch {
                loading = false
                failure = error.localizedDescription
            }
        }
    }

    private func switchOnlineChapter(to chapter: MangaChapter, atEnd: Bool, explicitPage: Int? = nil) async {
        guard let m = onlineTitle else { return }
        failure = nil
        do {
            let pageCount = try await mangaStore.fetchPageCount(client: life.client, bookId: m.id, chapterId: chapter.id)
            guard pageCount > 0 else {
                failure = "这一话暂时没有可加载的图片页"
                return
            }
            loadGeneration &+= 1
            inFlightPages.removeAll()
            failedPages.removeAll()
            pageCache.removeAllObjects()
            pageBackgrounds.removeAll()
            pageBubbles.removeAll()
            ocrInFlightPages.removeAll()

            activeChapter = chapter
            count = pageCount
            visibleScrollPages.removeAll()
            let target = explicitPage ?? (atEnd ? pageCount - 1 : 0)
            page = min(max(0, target), pageCount - 1)
            pageTick &+= 1
            if prefs.layout == .scroll { requestScrollToPage(page) }
            for d in -1...3 { ensureDecoded(page + d) }
            saveCurrentProgress()
            mangaStore.autoDownloadNextChapters(book: m, chapters: onlineChapters, currentChapter: chapter, client: life.client)
        } catch {
            failure = error.localizedDescription
        }
    }

    private func refreshRemoteCBZ(book: LibraryBook, before: BookReadingState) async {
        guard let fresh = await life.remoteBookReading(book) else { return }
        cbzMarks = fresh.bookmarks
        let localDate = BookReadingState.readDate(before.lastReadAt)
        let remoteDate = BookReadingState.readDate(fresh.state.lastReadAt)
        let remotePage = (MacComicHelper.pageFromCFI(fresh.state.cfi) ?? 0) - 1
        if remoteDate.timeIntervalSince(localDate) > 2, remotePage >= 0, remotePage < count, remotePage != page {
            remoteCandidate = fresh.state
            life.books.pendingConflict = (bookId: book.id, remote: fresh.state)
        }
    }

    private func scheduleSave() {
        saveTask?.cancel()
        saveTask = Task {
            try? await Task.sleep(for: .milliseconds(550))
            guard !Task.isCancelled else { return }
            saveCurrentProgress()
        }
    }

    private func pauseReadingClock() {
        guard !clockPaused else { return }
        saveCurrentProgress()
        clockPaused = true
    }

    private func resumeReadingClock() {
        let now = Date()
        clockPaused = false
        startedAt = now
        lastInteractionAt = now
    }

    private func accountableElapsed(now: Date = Date()) -> TimeInterval {
        guard !clockPaused else { return 0 }
        let activeEnd = min(now, lastInteractionAt.addingTimeInterval(Self.idleCutoff))
        return min(Self.idleCutoff, max(0, activeEnd.timeIntervalSince(startedAt)))
    }

    private func saveCurrentProgress() {
        guard count > 0 else { return }
        switch source {
        case .cbz(let book):
            guard book.id != 0 else { return }
            let now = Date()
            let elapsed = accountableElapsed(now: now)
            startedAt = now
            _ = life.reportBookProgress(PendingBookProgress(
                bookId: book.id,
                cfi: "cbz:\(page + 1)",
                fraction: Double(page + 1) / Double(count),
                chapterTitle: "第 \(page + 1) 页",
                chapterIndex: page,
                pendingSeconds: elapsed,
                prefs: nil,
                updatedAt: now,
                client: "mac"
            ))
        case .onlineManga(let m):
            guard let ch = activeChapter else { return }
            mangaStore.saveProgress(book: onlineTitle ?? m, chapter: ch, page: page, count: count, client: life.client)
            life.refreshMangaShelfFromLocalStore()
        }
    }

    private func flushOnClose() {
        saveTask?.cancel()
        noticeTask?.cancel()
        saveCurrentProgress()
        switch source {
        case .cbz(let book):
            let bid = book.id
            if bid > 0 {
                Task { @MainActor in
                    await life.waitForBookProgressFlush(bid)
                    await life.flushPendingBookProgress(only: bid)
                }
            }
        case .onlineManga:
            if let client = life.client {
                Task { @MainActor in
                    await mangaStore.flushOutbox(client: client)
                    life.refreshMangaShelfFromLocalStore()
                }
            }
        }
    }

    private func stayHereCBZ() {
        guard case .cbz(let book) = source, book.id > 0, count > 0 else { return }
        remoteCandidate = nil
        let now = Date()
        let elapsed = min(600, max(0, now.timeIntervalSince(startedAt)))
        startedAt = now
        let p = PendingBookProgress(
            bookId: book.id,
            cfi: "cbz:\(page + 1)",
            fraction: Double(page + 1) / Double(count),
            chapterTitle: "第 \(page + 1) 页",
            chapterIndex: page,
            pendingSeconds: elapsed,
            prefs: nil,
            updatedAt: now,
            client: "mac"
        )
        Task {
            if await life.forceSyncBookProgress(p) {
                showNotice("已把这台 Mac 的位置同步上去")
            }
        }
    }

    private func jumpToRemoteCBZ(_ remote: BookReadingState) {
        guard case .cbz(let book) = source else { return }
        remoteCandidate = nil
        life.acceptRemoteBookProgress(bookId: book.id, remoteCfi: remote.cfi)
        let targetOneBased = MacComicHelper.pageFromCFI(remote.cfi)
            ?? max(1, Int((remote.fraction * Double(max(1, count))).rounded()))
        jumpToPage(targetOneBased - 1, recordBack: false)
    }

    private func toggleBookmark() {
        guard count > 0 else { return }
        switch source {
        case .cbz(let book):
            let anchor = "cbz:\(page + 1)"
            Task {
                do {
                    if let existing = cbzMarks.first(where: { $0.cfi == anchor }) {
                        try await life.deleteBookBookmark(bookId: book.id, bookmarkId: existing.id)
                        cbzMarks.removeAll { $0.id == existing.id }
                        showNotice("已取消书签")
                    } else {
                        let mark = try await life.addBookBookmark(
                            bookId: book.id, cfi: anchor,
                            fraction: Double(page + 1) / Double(count),
                            chapter: "第 \(page + 1) 页", excerpt: ""
                        )
                        cbzMarks.insert(mark, at: 0)
                        showNotice("已添加第 \(page + 1) 页书签")
                    }
                } catch {
                    showNotice(error.localizedDescription)
                }
            }
        case .onlineManga(let m):
            guard let ch = activeChapter else { return }
            let added = mangaStore.toggleBookmark(book: onlineTitle ?? m, chapter: ch, page: page, count: count, client: life.client)
            life.refreshMangaShelfFromLocalStore()
            showNotice(added ? "已添加书签" : "已取消书签")
        }
    }

    private func showNotice(_ text: String) {
        notice = text
        noticeTask?.cancel()
        noticeTask = Task {
            try? await Task.sleep(for: .seconds(2.6))
            guard !Task.isCancelled else { return }
            notice = nil
        }
    }
}
