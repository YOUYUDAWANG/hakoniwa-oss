import SwiftUI
import UIKit

enum CBZComicLayout: String, CaseIterable, Codable {
    case rtl
    case ltr
    case double
    case scroll

    var label: String {
        switch self {
        case .rtl: return "日漫右开"
        case .ltr: return "左开单页"
        case .double: return "双页对开"
        case .scroll: return "条漫滚动"
        }
    }
}

enum CBZComicHelper {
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

    static func pairIndices(
        page: Int,
        count: Int,
        layout: CBZComicLayout,
        coverSingle: Bool,
        isWideSpread: (Int) -> Bool = { _ in false }
    ) -> [Int] {
        guard count > 0 else { return [] }
        let clamped = min(max(0, page), count - 1)
        guard layout == .double else { return [clamped] }
        if coverSingle && clamped == 0 { return [0] }
        let start = coverSingle ? (clamped % 2 == 1 ? clamped : clamped - 1) : (clamped % 2 == 0 ? clamped : clamped - 1)
        let a = min(max(0, start), count - 1)
        if isWideSpread(a) || isWideSpread(clamped) { return [clamped] }
        let b = a + 1
        guard b < count, !isWideSpread(b) else { return [a] }
        return [a, b]
    }
}

struct CBZSavedPrefs: Codable, Equatable {
    var layout: CBZComicLayout = .rtl
    var coverSingle: Bool = true
    var brightness: Double = 1.0
    var cropBorders: Bool = false
    var smartBackground: Bool = true
    var doubleTapZoom: Bool = true
    var hideBarsOnSwipe: Bool = false
    var webtoonGap: Bool = false

    static func load(bookId: Int) -> CBZSavedPrefs {
        guard let data = UserDefaults.standard.data(forKey: "hk.cbz.prefs.\(bookId)"),
              let decoded = try? JSONDecoder().decode(CBZSavedPrefs.self, from: data) else {
            return CBZSavedPrefs(hideBarsOnSwipe: bookId < 0)
        }
        return decoded
    }

    func save(bookId: Int) {
        if let data = try? JSONEncoder().encode(self) {
            UserDefaults.standard.set(data, forKey: "hk.cbz.prefs.\(bookId)")
        }
    }
}

struct BookComicReaderView: View {
    let source: ComicReaderSource

    @MainActor
    init(book: LibraryBook) {
        if book.isOnlineManga {
            let mangaId = -book.id
            let title = MangaNativeStore.shared.shelfById[mangaId]
                ?? MangaTitle(id: mangaId, title: book.displayTitle, lang: MangaNativeStore.shared.selectedLang.rawValue)
            self.source = .onlineManga(book: title)
        } else {
            self.source = .cbz(book)
        }
    }

    init(source: ComicReaderSource) {
        self.source = source
    }

    @Environment(ShuxiModel.self) private var life
    @Environment(\.dismiss) private var dismiss
    @Environment(\.scenePhase) private var scenePhase

    @State private var archive: BookEpubStreamArchive?
    @State private var cbzEntries: [String] = []
    @State private var comicInfo: ComicInfo?
    @State private var onlineBook: MangaTitle?
    @State private var onlineChapters: [MangaChapter] = []
    @State private var activeChapter: MangaChapter?
    @State private var count = 0
    @State private var page = 0
    @State private var selectionSlot = 0 // 支持 -1（上一话过渡页）与 count（下一话过渡页）

    @State private var cbzMarks: [BookBookmark] = []
    @State private var onlineBookState: MangaTitle?
    @State private var nextVolume: LibraryBook?
    @State private var backOriginPage: Int?
    @State private var backTurns = 0
    @State private var scrubOrigin: Int?
    @State private var scrubbing = false
    @State private var scrubValue: Double = 0
    @State private var chrome = true

    @State private var layout: CBZComicLayout = .rtl
    @State private var coverSingle = true
    @State private var brightness: Double = 1.0
    @State private var cropBorders = false
    @State private var smartBackground = true
    @State private var doubleTapZoom = true
    @State private var hideBarsOnSwipe = false
    @State private var webtoonGap = false
    @State private var autoScrollSpeed: CGFloat = 0

    @State private var ocrOverlayEnabled = false
    @State private var ocrTask: Task<Void, Never>?
    @State private var activeRecognizer: ComicTextRecognizer?
    @State private var pageOverlays: [Int: [ComicTextRecognizer.ParagraphOverlay]] = [:]
    @State private var pageBoundsSize: CGSize = .zero
    @State private var lookupPayload: ComicBubbleLookupPayload?
    @State private var coReadingPrompt: (title: String, chapter: String, quote: String, prefill: String, bookId: Int)?

    @State private var showOptions = false
    @State private var showBookmarks = false
    @State private var failure: String?
    @State private var message: String?
    @State private var started: Date?
    @State private var saveTask: Task<Void, Never>?
    @State private var marking = false
    @State private var thumbTick = 0
    @State private var pageTick = 0
    @State private var inFlightPages: Set<Int> = []
    @State private var failedPages: Set<Int> = []
    @State private var loadGeneration = 0
    @State private var retryChapter: MangaChapter?
    @State private var retryTarget = 0
    @State private var upscaleState = ComicUpscaleStatus.shared
    @State private var pageBackgrounds: [Int: ComicPageBackground] = [:]

    @State private var pageCache: NSCache<NSNumber, UIImage> = {
        let c = NSCache<NSNumber, UIImage>()
        c.countLimit = 24
        c.totalCostLimit = 140 * 1024 * 1024
        return c
    }()
    @State private var thumbCache: NSCache<NSNumber, UIImage> = {
        let c = NSCache<NSNumber, UIImage>()
        c.countLimit = 48
        return c
    }()

    private var bookStorageKey: Int {
        switch source {
        case .cbz(let b): return b.id
        case .onlineManga(let m, _, _, _): return -m.id
        }
    }

    private var amberTint: Color { ShuxiTheme.accent }
    private var darkCanvas: Color { ComicPageBackground.defaultDark }
    private var comicInk: Color { isLightStageTop ? ShuxiDramaPalette.inkOnLight : Color(white: 0.94) }
    private var comicHairline: Color { isLightStageTop ? Color.black.opacity(0.10) : Color.white.opacity(0.14) }

    private var isMarked: Bool {
        switch source {
        case .cbz:
            return cbzMarks.contains { $0.cfi == "cbz:\(page + 1)" }
        case .onlineManga:
            guard let ch = activeChapter, let mId = onlineBook?.id else { return false }
            let shelf = (onlineBookState ?? MangaNativeStore.shared.shelfById[mId]) ?? onlineBook
            return shelf?.marks?["\(ch.id)-\(page)"] != nil
        }
    }

    var body: some View {
        NavigationStack {
            ZStack {
                stageBackgroundLayer.ignoresSafeArea()
                if count > 0 {
                    comicStage
                        .brightness(-(1.0 - brightness) * 0.58)
                        .ignoresSafeArea()
                        .overlay(alignment: .top) {
                            if chrome {
                                comicTopBar
                                    .transition(.move(edge: .top).combined(with: .opacity))
                            }
                        }
                        .overlay(alignment: .bottom) {
                            VStack(spacing: 8) {
                                bottomOverlays
                                if chrome {
                                    bottomDock
                                        .transition(.move(edge: .bottom).combined(with: .opacity))
                                }
                            }
                        }
                        .overlay { pageLoadFeedback }
                } else if let failure {
                    ContentUnavailableView {
                        Label("无法打开漫画", systemImage: "book.pages")
                    } description: {
                        Text(failure)
                    } actions: {
                        Button("重试") {
                            Task {
                                if let chapter = retryChapter {
                                    await switchOnlineChapter(to: chapter, atEnd: retryTarget < 0,
                                                              explicitPage: retryTarget < 0 ? nil : retryTarget)
                                } else { await initialLoad() }
                            }
                        }
                    }
                    .foregroundStyle(.white)
                    .overlay(alignment: .top) { comicTopBar }
                } else if case .cbz(let bk) = source, let prog = life.books.downloadProgress[bk.id], prog > 0.01 {
                    ProgressView("正在下载漫画 \(Int((prog * 100).rounded()))%", value: prog)
                        .tint(amberTint)
                        .foregroundStyle(.white.opacity(0.85))
                        .padding(.horizontal, 48)
                        .frame(maxWidth: .infinity, maxHeight: .infinity)
                        .overlay(alignment: .top) { comicTopBar }
                } else {
                    ProgressView("正在打开漫画…")
                        .tint(.white.opacity(0.85))
                        .foregroundStyle(.white.opacity(0.85))
                        .frame(maxWidth: .infinity, maxHeight: .infinity)
                        .overlay(alignment: .top) { comicTopBar }
                }
            }
            .toolbar(.hidden, for: .navigationBar)
            .sheet(isPresented: $showOptions) { optionsSheet }
            .sheet(isPresented: $showBookmarks) { bookmarksSheet }
            .sheet(item: $lookupPayload) { payload in
                ComicBubbleExplainSheet(
                    bookId: max(1, abs(bookStorageKey)),
                    payload: payload,
                    onAskNijika: { quote in
                        let titleStr = source.titleText
                        let chTitle = activeChapter?.title ?? "第 \(page + 1) 页"
                        coReadingPrompt = (
                            title: titleStr,
                            chapter: chTitle,
                            quote: quote,
                            prefill: "我在看漫画《\(titleStr)》（\(chTitle)），这一句台词有点没看懂：\n「\(quote)」",
                            bookId: max(1, abs(bookStorageKey))
                        )
                    }
                )
                .environment(life)
            }
            .sheet(isPresented: Binding(get: { coReadingPrompt != nil }, set: { if !$0 { coReadingPrompt = nil } })) {
                if let p = coReadingPrompt {
                    ReaderCoReadingSheet(
                        bookId: p.bookId,
                        bookTitle: p.title,
                        chapter: p.chapter,
                        quote: p.quote,
                        initialPrefill: p.prefill,
                        spoilerMode: "protect",
                        onClose: {}
                    )
                    .environment(life)
                }
            }
            .alert("漫画", isPresented: Binding(get: { message != nil }, set: { if !$0 { message = nil } })) {
                Button("好") {}
            } message: { Text(message ?? "") }
        }
        .preferredColorScheme((chrome && isLightStageTop) ? .light : .dark)
        .statusBarHidden(count > 0 && !chrome)
        .task {
            await upscaleState.refresh()
            await initialLoad()
        }
        .onChange(of: page) { _, newVal in
            handlePageChanged(newVal)
        }
        .onChange(of: selectionSlot) { _, slot in
            if slot >= 0 && slot < count && slot != page {
                if hideBarsOnSwipe { chrome = false }
                page = slot
            }
        }
        .onChange(of: ocrOverlayEnabled) { _, enabled in
            if enabled { triggerOCRForCurrentPage() }
            else { ComicTextAnalysisScheduler.cancel(task: &ocrTask, recognizer: activeRecognizer); pageOverlays.removeAll() }
        }
        .onChange(of: layout) { _, _ in persistPrefs() }
        .onChange(of: coverSingle) { _, _ in persistPrefs() }
        .onChange(of: brightness) { _, _ in persistPrefs() }
        .onChange(of: cropBorders) { _, _ in persistPrefs(); invalidateProcessedPages() }
        .onChange(of: smartBackground) { _, _ in persistPrefs() }
        .onChange(of: doubleTapZoom) { _, _ in persistPrefs() }
        .onChange(of: hideBarsOnSwipe) { _, _ in persistPrefs() }
        .onChange(of: webtoonGap) { _, _ in persistPrefs() }
        .onChange(of: upscaleState.enabled) { _, _ in invalidateProcessedPages() }
        .onChange(of: scenePhase) { _, next in
            if next == .active { started = Date() } else { saveProgress(); started = nil }
        }
        .onDisappear {
            ocrTask?.cancel()
            autoScrollSpeed = 0
            saveTask?.cancel()
            saveProgress()
            loadGeneration &+= 1
            started = nil
        }
    }
}

// MARK: - 舞台视图、Aidoku 章节过渡卡、页边智能背景与操控栏

extension BookComicReaderView {
    private var navigationHeadline: String {
        if let ch = activeChapter { return ch.title }
        if let ciTitle = comicInfo?.title, !ciTitle.isEmpty { return ciTitle }
        return source.titleText
    }

    private var prevChapterItem: MangaChapter? {
        guard let cur = activeChapter, let idx = onlineChapters.firstIndex(where: { $0.id == cur.id }), idx > 0 else { return nil }
        let prev = onlineChapters[idx - 1]
        return prev.locked ? nil : prev
    }

    private var nextChapterItem: MangaChapter? {
        guard let cur = activeChapter, let idx = onlineChapters.firstIndex(where: { $0.id == cur.id }), idx + 1 < onlineChapters.count else { return nil }
        let nxt = onlineChapters[idx + 1]
        return nxt.locked ? nil : nxt
    }

    private var isAtLastPage: Bool {
        guard count > 0 else { return false }
        let indices = CBZComicHelper.pairIndices(page: page, count: count, layout: layout, coverSingle: coverSingle, isWideSpread: isWide)
        return (indices.max() ?? page) >= count - 1
    }

    private var isLightStageTop: Bool {
        smartBackground && (layout == .rtl || layout == .ltr) && (pageBackgrounds[page]?.isLightEdge == true)
    }

    @ViewBuilder
    private var stageBackgroundLayer: some View {
        if smartBackground, (layout == .rtl || layout == .ltr), let bg = pageBackgrounds[page] {
            switch bg {
            case .solid(let color):
                color
            case .verticalGradient(let colors):
                LinearGradient(colors: colors, startPoint: .top, endPoint: .bottom)
            }
        } else {
            darkCanvas
        }
    }

    private var comicTopBar: some View {
        let isDarkChrome = !isLightStageTop || count == 0
        let fg: Color = isDarkChrome ? Color(white: 0.94) : ShuxiDramaPalette.inkOnLight
        let hairline: Color = isDarkChrome ? Color.white.opacity(0.14) : Color.black.opacity(0.10)
        return HStack(spacing: 10) {
            Button {
                HibiHaptics.light()
                dismiss()
            } label: {
                HStack(spacing: 6) {
                    Image(systemName: "chevron.backward")
                        .font(.system(size: 15, weight: .semibold))
                    VStack(alignment: .leading, spacing: 0.5) {
                        Text(navigationHeadline)
                            .font(.system(size: 13.5, weight: .semibold))
                            .kerning(-0.2)
                            .lineLimit(1)
                        if count > 0 {
                            Text("第 \(page + 1) / \(count) 页")
                                .font(.system(size: 10.5).monospacedDigit())
                                .opacity(0.62)
                                .lineLimit(1)
                        }
                    }
                }
                .foregroundStyle(fg)
                .padding(.leading, 12)
                .padding(.trailing, 14)
                .frame(height: 44)
                .shuxiGlassCapsule(hairline: hairline, isDark: isDarkChrome)
            }
            .buttonStyle(.plain)
            .accessibilityLabel("返回")

            Spacer(minLength: 4)

            if count > 0 || !onlineChapters.isEmpty {
                HStack(spacing: 0) {
                    if count > 0 && layout != .double {
                        Button {
                            HibiHaptics.selection()
                            ocrOverlayEnabled.toggle()
                        } label: {
                            Image(systemName: "text.viewfinder")
                                .font(.system(size: 15.5, weight: .medium))
                                .foregroundStyle(ocrOverlayEnabled ? amberTint : fg)
                                .frame(width: 38, height: 44)
                                .contentShape(Rectangle())
                        }
                        .buttonStyle(.plain)
                        .accessibilityLabel(ocrOverlayEnabled ? "关闭页内识字" : "开启页内识字查词")
                    }

                    Button {
                        HibiHaptics.light()
                        showBookmarks = true
                    } label: {
                        Image(systemName: "list.bullet")
                            .font(.system(size: 15.5, weight: .medium))
                            .foregroundStyle(fg)
                            .frame(width: 38, height: 44)
                            .contentShape(Rectangle())
                    }
                    .buttonStyle(.plain)
                    .accessibilityLabel("目录书签")

                    if count > 0 {
                        Button {
                            Task { await toggleBookmark() }
                        } label: {
                            Image(systemName: isMarked ? "bookmark.fill" : "bookmark")
                                .font(.system(size: 15.5, weight: .medium))
                                .foregroundStyle(isMarked ? amberTint : fg)
                                .frame(width: 38, height: 44)
                                .contentShape(Rectangle())
                        }
                        .buttonStyle(.plain)
                        .accessibilityLabel(isMarked ? "移除书签" : "添加书签")
                        .disabled(marking)

                        Button {
                            HibiHaptics.light()
                            showOptions = true
                        } label: {
                            Image(systemName: "slider.horizontal.3")
                                .font(.system(size: 15.5, weight: .medium))
                                .foregroundStyle(fg)
                                .frame(width: 38, height: 44)
                                .contentShape(Rectangle())
                        }
                        .buttonStyle(.plain)
                        .accessibilityLabel("版式选项")
                    }
                }
                .padding(.horizontal, 4)
                .shuxiGlassCapsule(hairline: hairline, isDark: isDarkChrome)
            }
        }
        .padding(.horizontal, 14)
        .padding(.top, 6)
    }

    @ViewBuilder
    private var pageLoadFeedback: some View {
        let visible = CBZComicHelper.pairIndices(page: page, count: count, layout: layout,
                                                 coverSingle: coverSingle, isWideSpread: isWide)
        if selectionSlot >= 0 && selectionSlot < count {
            if let failed = visible.first(where: { failedPages.contains($0) }) {
                VStack(spacing: 12) {
                    Label("第 \(failed + 1) 页加载失败", systemImage: "photo.badge.exclamationmark")
                        .font(.headline)
                    Button {
                        HibiHaptics.light()
                        failedPages.remove(failed)
                        ensureDecoded(failed)
                    } label: {
                        Text("重新加载此页").font(.body.weight(.semibold))
                            .foregroundStyle(.black).frame(minHeight: 32)
                    }
                    .buttonStyle(.borderedProminent)
                    .tint(amberTint)
                }
                .padding(22)
                .background(.regularMaterial, in: RoundedRectangle(cornerRadius: 20))
            } else if imageAt(page) == nil && layout != .double {
                ProgressView().padding(18).background(.regularMaterial, in: Circle())
                    .allowsHitTesting(false)
            }
        }
    }

    @ViewBuilder
    private var comicStage: some View {
        switch layout {
        case .scroll:
            WebtoonComicScrollView(
                pageCount: count,
                currentPage: $page,
                imageTick: pageTick,
                pageGap: webtoonGap,
                autoScrollSpeed: autoScrollSpeed,
                languageHint: source.languageHint,
                imageAt: { imageAt($0) },
                onRequestPage: { ensureDecoded($0) },
                onToggleChrome: { withAnimation(.easeOut(duration: 0.16)) { chrome.toggle() } },
                onOCRPageLookup: { img, pt, boundsSize, idx in
                    runOnDemandWebtoonOCR(image: img, pointInImage: pt, boundsSize: boundsSize, pageIndex: idx)
                }
            )
        case .double:
            let indices = CBZComicHelper.pairIndices(page: page, count: count, layout: .double, coverSingle: coverSingle, isWideSpread: isWide)
            let ordered = indices.count == 2 ? [indices[1], indices[0]] : indices
            HStack(spacing: 0) {
                ForEach(ordered, id: \.self) { idx in
                    Group {
                        if let img = imageAt(idx) {
                            Image(uiImage: img).resizable().scaledToFit()
                        } else {
                            ProgressView().tint(.white.opacity(0.6))
                        }
                    }
                    .frame(maxWidth: .infinity, maxHeight: .infinity)
                }
            }
            .id("\(page)-\(coverSingle)")
            .overlay(pagedTapZones(rtl: true))
            .gesture(
                DragGesture(minimumDistance: 28)
                    .onEnded { val in
                        guard abs(val.translation.width) > abs(val.translation.height) * 1.2 else { return }
                        turn(delta: val.translation.width > 0 ? 1 : -1)
                    }
            )
        case .rtl, .ltr:
            let rtl = (layout == .rtl)
            TabView(selection: $selectionSlot) {
                if let prev = prevChapterItem {
                    chapterTransitionCard(finishedTitle: nil, nextTitle: prev.title, actionLabel: "进入上一话") {
                        Task { await switchOnlineChapter(to: prev, atEnd: true) }
                    }
                    .tag(-1)
                }
                ForEach(0..<count, id: \.self) { idx in
                    ZoomableComicPageView(
                        image: imageAt(idx),
                        doubleTapZoomEnabled: doubleTapZoom,
                        ocrOverlays: pageOverlays[idx] ?? [],
                        ocrOverlayEnabled: ocrOverlayEnabled,
                        languageHint: source.languageHint,
                        pageLabel: activeChapter.map { "\($0.title) · P\(idx + 1)" } ?? "第 \(idx + 1) 页",
                        onImageBoundsReady: { sz in
                            if pageBoundsSize != sz { pageBoundsSize = sz }
                            if idx == page, ocrOverlayEnabled,
                               let rec = activeRecognizer, !rec.observations.isEmpty,
                               let img = imageAt(idx) {
                                pageOverlays[idx] = rec.paragraphOverlays(in: sz, imageSize: img.size)
                            }
                        },
                        onLookupPayload: { payload in lookupPayload = payload },
                        onZoneTap: { zone in
                            if zone == 0 {
                                withAnimation(.easeOut(duration: 0.16)) { chrome.toggle() }
                            } else if zone < 0 {
                                turn(delta: rtl ? 1 : -1)
                            } else {
                                turn(delta: rtl ? -1 : 1)
                            }
                        }
                    )
                    .tag(idx)
                    .onAppear {
                        ensureDecoded(idx)
                        if idx == page && ocrOverlayEnabled && pageOverlays[idx] == nil {
                            triggerOCRForCurrentPage()
                        }
                    }
                }
                if let nxt = nextChapterItem {
                    chapterTransitionCard(finishedTitle: activeChapter?.title, nextTitle: nxt.title, actionLabel: "进入下一话") {
                        Task { await switchOnlineChapter(to: nxt, atEnd: false) }
                    }
                    .tag(count)
                }
            }
            .tabViewStyle(.page(indexDisplayMode: .never))
            .environment(\.layoutDirection, rtl ? .rightToLeft : .leftToRight)
            .id(activeChapter?.id)
        }
    }

    private func chapterTransitionCard(finishedTitle: String?, nextTitle: String, actionLabel: String, action: @escaping () -> Void) -> some View {
        VStack(spacing: 16) {
            if let finishedTitle {
                Text("已读完")
                    .font(.caption.weight(.semibold))
                    .foregroundStyle(.white.opacity(0.55))
                Text(finishedTitle)
                    .font(.title3.weight(.semibold))
                    .foregroundStyle(.white.opacity(0.82))
                    .multilineTextAlignment(.center)
            }
            Image(systemName: "arrow.down.circle")
                .font(.system(size: 26))
                .foregroundStyle(.white.opacity(0.35))
            Text(nextTitle)
                .font(.title2.weight(.bold))
                .foregroundStyle(.white)
                .multilineTextAlignment(.center)
                .padding(.horizontal, 24)
            Button(action: action) {
                Text(actionLabel)
                    .font(.subheadline.weight(.semibold))
                    .foregroundStyle(ShuxiDramaPalette.inkOnLight)
                    .padding(.horizontal, 22)
                    .frame(height: 42)
                    .background(.white, in: Capsule())
            }
            .buttonStyle(.plain)
            .padding(.top, 6)
        }
        .frame(maxWidth: .infinity, maxHeight: .infinity)
        .background(darkCanvas)
        .onTapGesture { withAnimation(.easeOut(duration: 0.16)) { chrome.toggle() } }
    }

    private func pagedTapZones(rtl: Bool) -> some View {
        HStack(spacing: 0) {
            Color.clear.contentShape(Rectangle()).onTapGesture { turn(delta: rtl ? 1 : -1) }
            Color.clear.contentShape(Rectangle()).onTapGesture { withAnimation(.easeOut(duration: 0.16)) { chrome.toggle() } }
            Color.clear.contentShape(Rectangle()).onTapGesture { turn(delta: rtl ? -1 : 1) }
        }
    }

    @ViewBuilder
    private var bottomOverlays: some View {
        HStack(spacing: 10) {
            if layout == .scroll && autoScrollSpeed > 0 {
                Button {
                    HibiHaptics.selection()
                    autoScrollSpeed = 0
                } label: {
                    Label("暂停滚动", systemImage: "pause.circle.fill")
                        .font(.caption.weight(.semibold))
                        .foregroundStyle(ShuxiDramaPalette.inkOnLight)
                        .padding(.horizontal, 16)
                        .frame(height: 36)
                        .background(.white, in: Capsule())
                }
                .buttonStyle(.plain)
            }
            if chrome, let origin = backOriginPage {
                Button {
                    HibiHaptics.selection()
                    backOriginPage = nil
                    jumpToPage(origin, recordBack: false)
                } label: {
                    Label("回到第 \(origin + 1) 页", systemImage: "arrow.uturn.backward")
                        .font(.caption.weight(.medium))
                        .foregroundStyle(.white)
                        .padding(.horizontal, 14)
                        .frame(height: 36)
                        .background(.ultraThinMaterial, in: Capsule())
                }
                .buttonStyle(.plain)
            }
            if isAtLastPage {
                if (layout == .scroll || layout == .double), let nxt = nextChapterItem {
                    Button {
                        HibiHaptics.selection()
                        Task { await switchOnlineChapter(to: nxt, atEnd: false) }
                    } label: {
                        Label("下一话 · \(nxt.title)", systemImage: "arrow.right.circle.fill")
                            .font(.caption.weight(.semibold))
                            .foregroundStyle(ShuxiDramaPalette.inkOnLight)
                            .padding(.horizontal, 16)
                            .frame(height: 38)
                            .background(.white, in: Capsule())
                    }
                    .buttonStyle(.plain)
                } else if case .cbz = source, let next = nextVolume {
                    Button {
                        saveProgress()
                        life.openNextVolume(next)
                    } label: {
                        let lbl = next.series?.displayLabel ?? next.displayTitle
                        Label("下一卷 · \(lbl)", systemImage: "arrow.right.circle.fill")
                            .font(.caption.weight(.semibold))
                            .foregroundStyle(ShuxiDramaPalette.inkOnLight)
                            .padding(.horizontal, 16)
                            .frame(height: 38)
                            .background(.white, in: Capsule())
                    }
                    .buttonStyle(.plain)
                }
            }
        }
        .padding(.bottom, chrome ? 4 : 14)
    }

    private var bottomDock: some View {
        let isDarkChrome = !isLightStageTop
        let fg = comicInk
        let hairline = comicHairline
        let isRTLScrub = (layout == .rtl || layout == .double)
        let activePage = scrubbing ? min(max(0, Int(scrubValue.rounded())), max(0, count - 1)) : page
        return VStack(spacing: 8) {
            ScrollViewReader { proxy in
                ScrollView(.horizontal, showsIndicators: false) {
                    LazyHStack(spacing: 6) {
                        ForEach(0..<count, id: \.self) { idx in
                            Button { jumpToPage(idx) } label: {
                                Group {
                                    if let img = thumbAt(idx) ?? imageAt(idx) {
                                        Image(uiImage: img).resizable().scaledToFill()
                                    } else {
                                        Text("\(idx + 1)").font(.caption2).foregroundStyle(fg.opacity(0.55))
                                    }
                                }
                                .frame(width: 34, height: 48)
                                .background(fg.opacity(0.06))
                                .clipShape(RoundedRectangle(cornerRadius: 5, style: .continuous))
                                .overlay(
                                    RoundedRectangle(cornerRadius: 5, style: .continuous)
                                        .strokeBorder(idx == activePage ? amberTint : hairline, lineWidth: idx == activePage ? 1.8 : 0.6)
                                )
                            }
                            .buttonStyle(.plain)
                            .id(idx)
                            .onAppear {
                                if abs(idx - page) <= 3 { ensureDecoded(idx) }
                            }
                        }
                    }
                    .padding(.horizontal, 12)
                }
                .environment(\.layoutDirection, isRTLScrub ? .rightToLeft : .leftToRight)
                .frame(height: 52)
                .onAppear { proxy.scrollTo(page, anchor: .center) }
                .onChange(of: page) { _, target in
                    withAnimation(.easeOut(duration: 0.16)) { proxy.scrollTo(target, anchor: .center) }
                }
            }

            HStack(spacing: 12) {
                Text("\(activePage + 1) / \(count)")
                    .font(.system(size: 12.5, weight: .semibold).monospacedDigit())
                    .foregroundStyle(fg)
                    .frame(minWidth: 50, alignment: .leading)
                if count > 1 {
                    DramaCapsuleScrubber(
                        value: Binding(
                            get: { scrubbing ? scrubValue : Double(page) },
                            set: { scrubValue = $0 }
                        ),
                        maxValue: Double(max(1, count - 1)),
                        isRTL: isRTLScrub,
                        trackColor: fg.opacity(0.18),
                        fillColor: amberTint,
                        thumbColor: isDarkChrome ? Color(white: 0.95) : .white,
                        disabled: count <= 1,
                        onEditingChanged: { editing in
                            if editing {
                                scrubOrigin = page
                                scrubValue = Double(page)
                                scrubbing = true
                            } else if scrubbing {
                                scrubbing = false
                                let target = min(max(0, Int(scrubValue.rounded())), max(0, count - 1))
                                if let origin = scrubOrigin, abs(origin - target) >= 2 {
                                    backOriginPage = origin
                                    backTurns = 0
                                }
                                scrubOrigin = nil
                                jumpToPage(target, recordBack: false)
                                scheduleSave()
                            }
                        }
                    )
                }
                if let ch = activeChapter {
                    Text(ch.title)
                        .font(.system(size: 11.5))
                        .foregroundStyle(fg.opacity(0.60))
                        .lineLimit(1)
                        .frame(maxWidth: 88, alignment: .trailing)
                }
            }
            .padding(.horizontal, 14)
        }
        .padding(.vertical, 10)
        .background(.ultraThinMaterial, in: RoundedRectangle(cornerRadius: 22, style: .continuous))
        .overlay(
            RoundedRectangle(cornerRadius: 22, style: .continuous)
                .strokeBorder(hairline, lineWidth: 0.5)
        )
        .shadow(color: .black.opacity(isDarkChrome ? 0.36 : 0.12), radius: 16, y: 6)
        .padding(.horizontal, 14)
        .padding(.bottom, 8)
    }

    private var optionsSheet: some View {
        let isLight = (chrome && isLightStageTop)
        let sheetInk: Color = isLight ? ShuxiDramaPalette.inkOnLight : Color(white: 0.94)
        let sheetHairline: Color = isLight ? Color.black.opacity(0.09) : Color.white.opacity(0.11)
        return NavigationStack {
            ScrollView {
                VStack(alignment: .leading, spacing: 20) {
                    VStack(alignment: .leading, spacing: 10) {
                        Text("翻页方式")
                            .font(.footnote.weight(.semibold))
                            .foregroundStyle(.secondary)
                        ReaderPillPicker(values: CBZComicLayout.allCases, selection: layout, theme: isLight ? .paper : .night, label: \.label) {
                            layout = $0
                        }
                        if layout == .double {
                            Toggle("封面独立成页", isOn: $coverSingle)
                                .tint(amberTint)
                                .padding(.top, 4)
                        }
                    }

                    Rectangle().fill(sheetHairline).frame(height: 0.5)

                    VStack(alignment: .leading, spacing: 8) {
                        HStack {
                            Text("画面亮度")
                                .font(.footnote.weight(.semibold))
                                .foregroundStyle(.secondary)
                            Spacer()
                            Text("\(Int((brightness * 100).rounded()))%")
                                .font(.caption.monospacedDigit())
                                .foregroundStyle(.secondary)
                        }
                        HStack(spacing: 10) {
                            Image(systemName: "sun.min")
                                .font(.caption)
                                .foregroundStyle(.secondary)
                            DramaCapsuleScrubber(
                                value: Binding(
                                    get: { brightness - 0.25 },
                                    set: { brightness = min(1.0, max(0.25, $0 + 0.25)) }
                                ),
                                maxValue: 0.75,
                                trackColor: sheetInk.opacity(0.16),
                                fillColor: amberTint,
                                thumbColor: isLight ? .white : Color(white: 0.95),
                                onEditingChanged: { _ in }
                            )
                            Image(systemName: "sun.max")
                                .font(.caption)
                                .foregroundStyle(.secondary)
                        }
                        .accessibilityLabel("亮度")
                    }

                    Rectangle().fill(sheetHairline).frame(height: 0.5)

                    VStack(alignment: .leading, spacing: 12) {
                        Text("画面与阅读")
                            .font(.footnote.weight(.semibold))
                            .foregroundStyle(.secondary)
                        Toggle("自动裁边", isOn: $cropBorders).tint(amberTint)
                        Toggle("背景跟随画面", isOn: $smartBackground).tint(amberTint)
                        Toggle("双击放大", isOn: $doubleTapZoom).tint(amberTint)
                        Toggle("翻页隐藏工具栏", isOn: $hideBarsOnSwipe).tint(amberTint)

                        if upscaleState.isSelectedInstalled {
                            Toggle("画面高清增强", isOn: $upscaleState.enabled).tint(amberTint)
                            HStack {
                                Text("自动锐化低清分镜")
                                    .font(.caption)
                                    .foregroundStyle(.secondary)
                                Spacer()
                                Button("释放空间", role: .destructive) {
                                    Task { await upscaleState.removeInstalled() }
                                }
                                .font(.caption)
                            }
                        } else {
                            HStack {
                                VStack(alignment: .leading, spacing: 2) {
                                    Text("画面高清增强")
                                        .font(.body)
                                    Text("首次开启需下载轻量增强包")
                                        .font(.caption)
                                        .foregroundStyle(.secondary)
                                }
                                Spacer()
                                if upscaleState.downloading {
                                    ProgressView().tint(amberTint)
                                } else {
                                    Button("开启") {
                                        Task { await upscaleState.downloadBuiltInWaifu2x() }
                                    }
                                    .font(.subheadline.weight(.semibold))
                                    .foregroundStyle(amberTint)
                                }
                            }
                        }
                        if !upscaleState.statusText.isEmpty {
                            Text(upscaleState.statusText).font(.caption).foregroundStyle(.secondary)
                        }

                        if layout == .scroll {
                            Rectangle().fill(sheetHairline).frame(height: 0.5).padding(.vertical, 2)
                            Toggle("条漫页间留白", isOn: $webtoonGap).tint(amberTint)
                            VStack(alignment: .leading, spacing: 8) {
                                Text("自动滚动").font(.subheadline)
                                ReaderPillPicker(values: [0, 36, 64], selection: Int(autoScrollSpeed), theme: isLight ? .paper : .night, label: { $0 == 0 ? "关闭" : ($0 == 36 ? "慢速" : "快速") }) {
                                    autoScrollSpeed = CGFloat($0)
                                }
                            }
                        }
                    }

                    if onlineBook != nil {
                        Rectangle().fill(sheetHairline).frame(height: 0.5)
                        VStack(alignment: .leading, spacing: 10) {
                            Text("自动离线后续章节")
                                .font(.footnote.weight(.semibold))
                                .foregroundStyle(.secondary)
                            ReaderPillPicker(values: [0, 1, 3], selection: MangaNativeStore.shared.autoDownloadAhead, theme: isLight ? .paper : .night, label: { $0 == 0 ? "关闭" : "后 \($0) 话" }) {
                                MangaNativeStore.shared.autoDownloadAhead = $0
                            }
                        }
                    }
                }
                .padding(.horizontal, 20)
                .padding(.vertical, 16)
            }
            .navigationTitle("漫画选项").navigationBarTitleDisplayMode(.inline)
            .toolbar { Button("完成") { showOptions = false } }
        }
        .preferredColorScheme(isLight ? .light : .dark)
        .presentationDetents([.medium, .large])
        .presentationDragIndicator(.visible)
    }
    private var bookmarksSheet: some View {
        NavigationStack {
            List {
                switch source {
                case .onlineManga(let m, _, _, _):
                    let shelf = (onlineBookState ?? MangaNativeStore.shared.shelfById[m.id]) ?? m
                    let onlineMarks = (shelf.marks ?? [:]).values.sorted { $0.at > $1.at }
                    Section("书签") {
                        if onlineMarks.isEmpty {
                            Text("还没有书签").foregroundStyle(.secondary)
                        }
                        ForEach(Array(onlineMarks.enumerated()), id: \.offset) { _, mk in
                            Button {
                                showBookmarks = false
                                guard let target = mk.chapter.resolve(in: onlineChapters) else {
                                    message = "请从作品详情打开这枚书签"
                                    return
                                }
                                if target.id != activeChapter?.id {
                                    Task { await switchOnlineChapter(to: target, atEnd: false, explicitPage: mk.page) }
                                } else {
                                    jumpToPage(mk.page)
                                }
                            } label: {
                                HStack {
                                    Text(mk.chapter.title.isEmpty ? "第 \(mk.page + 1) 页" : mk.chapter.title)
                                    Spacer()
                                    Text("\(mk.page + 1) / \(max(1, mk.count))").foregroundStyle(.secondary)
                                }
                            }
                        }
                    }
                    if !onlineChapters.isEmpty {
                        Section("章节切换") {
                            ForEach(onlineChapters) { ch in
                                Button {
                                    showBookmarks = false
                                    if ch.id != activeChapter?.id {
                                        let start = shelf.startPage(for: ch)
                                        Task { await switchOnlineChapter(to: ch, atEnd: false, explicitPage: start) }
                                    }
                                } label: {
                                    HStack {
                                        Text(ch.title)
                                            .foregroundStyle(ch.id == activeChapter?.id ? amberTint : .primary)
                                        Spacer()
                                        if ch.id == activeChapter?.id {
                                            Image(systemName: "checkmark").foregroundStyle(amberTint)
                                        }
                                    }
                                }
                                .disabled(ch.locked)
                            }
                        }
                    }
                case .cbz:
                    if cbzMarks.isEmpty {
                        ContentUnavailableView("还没有漫画书签", systemImage: "bookmark")
                    }
                    ForEach(cbzMarks.sorted { $0.fraction < $1.fraction }) { mark in
                        if let n = Int(mark.cfi.dropFirst(4)), n >= 1, n <= count {
                            Button {
                                jumpToPage(n - 1)
                                showBookmarks = false
                            } label: {
                                HStack {
                                    Text(mark.chapterTitle.isEmpty ? "第 \(n) 页" : mark.chapterTitle)
                                    Spacer()
                                    Text("\(n) / \(count)").foregroundStyle(.secondary)
                                }
                            }
                        }
                    }
                }
            }
            .navigationTitle("目录与书签").navigationBarTitleDisplayMode(.inline)
            .toolbar { Button("完成") { showBookmarks = false } }
        }
        .preferredColorScheme((chrome && isLightStageTop) ? .light : .dark)
        .presentationDetents([.medium, .large])
    }

    private func jumpToPage(_ target: Int, recordBack: Bool = true) {
        let clamped = min(max(0, target), max(0, count - 1))
        if recordBack && abs(clamped - page) >= 2 {
            backOriginPage = page
            backTurns = 0
        } else if !recordBack {
            backOriginPage = nil
        }
        page = clamped
        selectionSlot = clamped
        ensureDecoded(clamped)
    }

    private func turn(delta: Int) {
        if hideBarsOnSwipe && chrome {
            withAnimation(.easeOut(duration: 0.16)) { chrome = false }
        }
        if layout == .double {
            let cur = CBZComicHelper.pairIndices(page: page, count: count, layout: .double, coverSingle: coverSingle, isWideSpread: isWide)
            let next = delta > 0 ? (cur.max() ?? page) + 1 : (cur.min() ?? page) - 1
            if (0..<count).contains(next) {
                jumpToPage(next, recordBack: false)
            } else if delta > 0, let nxt = nextChapterItem {
                Task { await switchOnlineChapter(to: nxt, atEnd: false) }
            } else if delta < 0, let prev = prevChapterItem {
                Task { await switchOnlineChapter(to: prev, atEnd: true) }
            }
            return
        }
        let next = page + delta
        if (0..<count).contains(next) {
            jumpToPage(next, recordBack: false)
        } else if (layout == .rtl || layout == .ltr) {
            if next < 0, prevChapterItem != nil {
                withAnimation(.easeOut(duration: 0.18)) { selectionSlot = -1 }
            } else if next >= count, nextChapterItem != nil {
                withAnimation(.easeOut(duration: 0.18)) { selectionSlot = count }
            }
        }
    }

    private func handlePageChanged(_ newVal: Int) {
        if selectionSlot != newVal { selectionSlot = newVal }
        if backOriginPage != nil {
            backTurns += 1
            if backTurns >= 4 { backOriginPage = nil }
        }
        for d in -1...3 { ensureDecoded(newVal + d) }
        if newVal >= count - 3, let nxt = nextChapterItem, let m = onlineBook, let client = life.client {
            Task {
                if let cnt = try? await MangaNativeStore.shared.fetchPageCount(client: client, bookId: m.id, chapterId: nxt.id), cnt > 0 {
                    for pIdx in 0..<min(2, cnt) {
                        _ = try? await MangaNativeStore.shared.loadPageData(client: client, bookId: m.id, chapterId: nxt.id, pageIndex: pIdx)
                    }
                }
            }
        }
        if ocrOverlayEnabled {
            triggerOCRForCurrentPage()
        }
        scheduleSave()
    }

    private func isWide(_ idx: Int) -> Bool {
        guard let img = pageCache.object(forKey: NSNumber(value: idx)) else { return false }
        return img.size.width > img.size.height * 1.15
    }

    private func imageAt(_ idx: Int) -> UIImage? {
        _ = pageTick
        return pageCache.object(forKey: NSNumber(value: idx))
    }

    private func thumbAt(_ idx: Int) -> UIImage? {
        _ = thumbTick
        return thumbCache.object(forKey: NSNumber(value: idx))
    }

    private func invalidateProcessedPages() {
        loadGeneration &+= 1
        failedPages.removeAll()
        inFlightPages.removeAll()
        pageCache.removeAllObjects()
        pageBackgrounds.removeAll()
        pageOverlays.removeAll()
        pageTick += 1
        ensureDecoded(page)
        for d in -1...2 { ensureDecoded(page + d) }
    }

    private func ensureDecoded(_ idx: Int) {
        guard idx >= 0, idx < count,
              pageCache.object(forKey: NSNumber(value: idx)) == nil,
              !inFlightPages.contains(idx), !failedPages.contains(idx) else { return }
        let generation = loadGeneration
        inFlightPages.insert(idx)

        let key = NSNumber(value: idx)
        let entryName = idx < cbzEntries.count ? cbzEntries[idx] : nil
        let curArchive = archive
        let mId = onlineBook?.id
        let chId = activeChapter?.id
        let client = life.client
        let crop = cropBorders
        let doUpscale = upscaleState.enabled && upscaleState.isSelectedInstalled
        let modelName = upscaleState.selectedModelFile
        let screenBounds = UIScreen.main.bounds
        let maxPx = max(screenBounds.width, screenBounds.height) * UIScreen.main.scale * 1.6
        let isLandscape = screenBounds.width > screenBounds.height

        Task {
            let rawData: Data?
            if let curArchive, let entryName {
                rawData = await Task.detached(priority: .userInitiated) {
                    curArchive.readEntry(named: entryName)
                }.value
            } else if let mId, let chId {
                rawData = try? await MangaNativeStore.shared.loadPageData(
                    client: client, bookId: mId, chapterId: chId, pageIndex: idx
                )
            } else {
                rawData = nil
            }

            guard let data = rawData else {
                if self.loadGeneration == generation {
                    self.inFlightPages.remove(idx)
                    self.failedPages.insert(idx)
                }
                return
            }

            let thumb = thumbCache.object(forKey: key) == nil
                ? await Task.detached(priority: .utility) { ComicDownsampler.decodeThumbnail(data: data) }.value
                : nil

            var processed = await Task.detached(priority: .userInitiated) {
                guard var img = ComicDownsampler.decode(data: data, maxPixelDimension: maxPx) else { return nil as UIImage? }
                if crop { img = ComicBorderCropper.crop(img) }
                return img
            }.value

            if let base = processed, doUpscale,
               let up = await ComicUpscaleModelManager.shared.upscaleIfNeeded(base, modelFileName: modelName) {
                processed = up
            }

            guard let finalImg = processed else {
                if self.loadGeneration == generation {
                    self.inFlightPages.remove(idx)
                    self.failedPages.insert(idx)
                }
                return
            }
            let bg = await Task.detached(priority: .utility) {
                ComicPageBackground.choose(for: finalImg, isLandscape: isLandscape)
            }.value

            guard self.loadGeneration == generation, idx < self.count else { return }
            if let thumb { self.thumbCache.setObject(thumb, forKey: key) }
            let cost = Int(finalImg.size.width * finalImg.size.height * finalImg.scale * finalImg.scale * 4)
            self.pageCache.setObject(finalImg, forKey: key, cost: max(1, cost))
            self.pageBackgrounds[idx] = bg
            self.inFlightPages.remove(idx)
            self.pageTick += 1
            self.thumbTick += 1
            if idx == self.page && self.onlineBook != nil && self.started != nil { self.scheduleSave() }
            if idx == self.page && self.ocrOverlayEnabled && self.pageOverlays[idx] == nil {
                self.triggerOCRForCurrentPage()
            }
        }
    }

    private func applySavedPrefs(for bookId: Int) {
        let p = CBZSavedPrefs.load(bookId: bookId)
        layout = p.layout
        coverSingle = p.coverSingle
        brightness = p.brightness
        cropBorders = p.cropBorders
        smartBackground = p.smartBackground
        doubleTapZoom = p.doubleTapZoom
        hideBarsOnSwipe = p.hideBarsOnSwipe
        webtoonGap = p.webtoonGap
    }

    private func initialLoad() async {
        failure = nil
        switch source {
        case .cbz(let book):
            do {
                let hasSaved = UserDefaults.standard.data(forKey: "hk.cbz.prefs.\(book.id)") != nil
                applySavedPrefs(for: book.id)
                async let remote = life.remoteBookReading(book)
                let url = try await life.ensureBookLocal(book)
                let env = await remote ?? life.localBookReading(book)
                try Task.checkCancellation()
                guard let arc = BookEpubStreamArchive.open(fileURL: url) else {
                    throw BookLocalError.badSignature("cbz")
                }
                let sorted = CBZComicHelper.sortedImageEntries(from: arc.entryList)
                guard !sorted.isEmpty else { throw BookLocalError.badSignature("cbz") }
                let info = ComicInfo.load(from: arc)
                comicInfo = info
                if !hasSaved, let info {
                    if info.manga == .no { layout = .ltr }
                    else if info.isRightToLeft { layout = .rtl }
                }
                archive = arc
                cbzEntries = sorted
                count = sorted.count
                cbzMarks = env.bookmarks
                nextVolume = life.nextSeriesVolume(after: book, remoteHint: env.nextVolume)
                let p1 = env.state.cfi.hasPrefix("cbz:") ? (Int(env.state.cfi.dropFirst(4)) ?? 1) : 1
                let startPage = min(sorted.count - 1, max(0, p1 - 1))
                page = startPage
                selectionSlot = startPage
                started = Date()
                ensureDecoded(startPage)
                for d in -1...3 { ensureDecoded(startPage + d) }
                scheduleSave()
            } catch is CancellationError {} catch {
                failure = error.localizedDescription
            }
        case .onlineManga(let m, let chs, let initCh, let initPg):
            applySavedPrefs(for: bookStorageKey)
            let store = MangaNativeStore.shared
            let resolvedTitle = store.shelfById[m.id] ?? m
            onlineBook = resolvedTitle
            onlineBookState = resolvedTitle
            if let initCh, !chs.isEmpty {
                onlineChapters = chs
                await switchOnlineChapter(to: initCh, atEnd: false, explicitPage: initPg)
                return
            }
            // 深链 shuxi://manga/{mid} 直接打开时自行加载章节目录与续读位置（离线则回退本机已下载章节）。
            do {
                let fetched: [MangaChapter]
                if let client = life.client {
                    fetched = try await store.fetchChapters(client: client, bookId: resolvedTitle.id)
                } else {
                    fetched = store.downloadedChapters(for: resolvedTitle.id).map(\.chapter).sorted { $0.id < $1.id }
                }
                try Task.checkCancellation()
                guard !fetched.isEmpty else {
                    failure = life.client == nil ? "当前离线，且这部漫画尚未缓存离线章节" : "这部漫画目前没有可阅读的章节"
                    return
                }
                onlineChapters = fetched
                let resumeChapter = initCh
                    ?? resolvedTitle.progress?.chapter.resolve(in: fetched)
                    ?? fetched.first { !$0.locked }
                    ?? fetched[0]
                let targetPage = initPg ?? resolvedTitle.startPage(for: resumeChapter)
                await switchOnlineChapter(to: resumeChapter, atEnd: false, explicitPage: targetPage)
            } catch is CancellationError {} catch {
                let offline = store.downloadedChapters(for: resolvedTitle.id).map(\.chapter).sorted { $0.id < $1.id }
                if let first = offline.first {
                    onlineChapters = offline
                    await switchOnlineChapter(to: first, atEnd: false, explicitPage: resolvedTitle.startPage(for: first))
                } else {
                    failure = error.localizedDescription
                }
            }
        }
    }

    private func switchOnlineChapter(to chapter: MangaChapter, atEnd: Bool, explicitPage: Int? = nil) async {
        guard let m = onlineBook, !chapter.locked else { return }
        saveTask?.cancel()
        saveProgress()
        loadGeneration &+= 1
        let generation = loadGeneration
        failedPages.removeAll()
        backOriginPage = nil
        scrubOrigin = nil
        retryChapter = chapter
        retryTarget = explicitPage ?? (atEnd ? -1 : 0)
        failure = nil
        ComicTextAnalysisScheduler.cancel(task: &ocrTask, recognizer: activeRecognizer)
        pageOverlays.removeAll()
        inFlightPages.removeAll()
        pageCache.removeAllObjects()
        thumbCache.removeAllObjects()
        pageBackgrounds.removeAll()
        activeChapter = chapter
        count = 0
        pageTick += 1
        thumbTick += 1

        do {
            let cnt = try await MangaNativeStore.shared.fetchPageCount(client: life.client, bookId: m.id, chapterId: chapter.id)
            guard generation == loadGeneration, !Task.isCancelled else { return }
            guard cnt > 0 else { throw URLError(.zeroByteResource) }
            if let explicitPage, explicitPage >= cnt {
                failure = "本话页数有变化，已保留原进度。请重试或返回目录。"
                return
            }
            count = cnt
            let target = min(cnt - 1, max(0, explicitPage ?? (atEnd ? cnt - 1 : 0)))
            page = target
            selectionSlot = target
            started = Date()
            ensureDecoded(target)
            for d in -1...3 { ensureDecoded(target + d) }
            MangaNativeStore.shared.autoDownloadNextChapters(
                book: m, chapters: onlineChapters, currentChapter: chapter, client: life.client
            )
            scheduleSave()
        } catch is CancellationError {} catch {
            guard generation == loadGeneration else { return }
            failure = "暂时无法获取本话内容"
        }
    }

    private func triggerOCRForCurrentPage() {
        let targetIdx = page
        let img = imageAt(targetIdx)
        let boundsSz = pageBoundsSize.width > 1 ? pageBoundsSize : UIScreen.main.bounds.size
        ComicTextAnalysisScheduler.schedule(
            task: &ocrTask,
            recognizer: &activeRecognizer,
            image: img,
            language: source.languageHint
        ) {
            guard self.ocrOverlayEnabled,
                  let rec = self.activeRecognizer,
                  let pageImg = self.imageAt(targetIdx) else { return }
            self.pageOverlays[targetIdx] = rec.paragraphOverlays(in: boundsSz, imageSize: pageImg.size)
        }
    }

    private func runOnDemandWebtoonOCR(image: UIImage, pointInImage: CGPoint, boundsSize: CGSize, pageIndex: Int) {
        let lang = source.languageHint
        let chTitle = activeChapter?.title ?? "第 \(pageIndex + 1) 页"
        Task {
            let rec = ComicTextRecognizer()
            await rec.analyze(image, language: lang)
            let dummy = UIView(frame: CGRect(origin: .zero, size: boundsSize))
            if let hit = rec.findText(at: pointInImage, in: dummy, imageSize: image.size) {
                let res = BookOfflineDictionary.shared.lookupPrefix(in: hit.text, lang: lang)
                let matched = res.matched.isEmpty ? String(hit.text.prefix(1)) : res.matched
                lookupPayload = ComicBubbleLookupPayload(
                    matchedWord: matched, lookupSlice: hit.text, fullSentence: hit.fullText,
                    entry: res.entry, pageLabel: chTitle
                )
            } else {
                let overlays = rec.paragraphOverlays(in: boundsSize, imageSize: image.size)
                if let nearest = overlays.min(by: {
                    hypot($0.rect.midX - pointInImage.x, $0.rect.midY - pointInImage.y)
                    < hypot($1.rect.midX - pointInImage.x, $1.rect.midY - pointInImage.y)
                }), hypot(nearest.rect.midX - pointInImage.x, nearest.rect.midY - pointInImage.y) < 120 {
                    let res = BookOfflineDictionary.shared.lookupPrefix(in: nearest.text, lang: lang)
                    let matched = res.matched.isEmpty ? String(nearest.text.prefix(1)) : res.matched
                    lookupPayload = ComicBubbleLookupPayload(
                        matchedWord: matched, lookupSlice: nearest.text, fullSentence: nearest.text,
                        entry: res.entry, pageLabel: chTitle
                    )
                } else {
                    life.showNotice("这一处没有识别到台词文字")
                }
            }
        }
    }

    private func persistPrefs() {
        CBZSavedPrefs(
            layout: layout,
            coverSingle: coverSingle,
            brightness: brightness,
            cropBorders: cropBorders,
            smartBackground: smartBackground,
            doubleTapZoom: doubleTapZoom,
            hideBarsOnSwipe: hideBarsOnSwipe,
            webtoonGap: webtoonGap
        ).save(bookId: bookStorageKey)
    }

    private func scheduleSave() {
        saveTask?.cancel()
        saveTask = Task {
            do { try await Task.sleep(for: .milliseconds(750)); saveProgress() } catch {}
        }
    }

    private func saveProgress() {
        guard count > 0, scrubOrigin == nil else { return }
        switch source {
        case .cbz(let book):
            guard let started else { return }
            let now = Date()
            self.started = now
            let p1 = page + 1
            _ = life.reportBookProgress(PendingBookProgress(
                bookId: book.id,
                cfi: "cbz:\(p1)",
                fraction: Double(p1) / Double(count),
                chapterTitle: "第 \(p1) 页",
                chapterIndex: page,
                pendingSeconds: min(300, now.timeIntervalSince(started)),
                prefs: nil,
                updatedAt: now
            ))
        case .onlineManga(let m, _, _, _):
            guard let ch = activeChapter, imageAt(page) != nil, !failedPages.contains(page) else { return }
            MangaNativeStore.shared.saveProgress(book: m, chapter: ch, page: page, count: count, client: life.client)
            onlineBookState = MangaNativeStore.shared.shelfById[m.id]
        }
    }

    private func toggleBookmark() async {
        guard count > 0 else { return }
        marking = true
        defer { marking = false }
        switch source {
        case .cbz(let book):
            let anchor = "cbz:\(page + 1)"
            do {
                if let existing = cbzMarks.first(where: { $0.cfi == anchor }) {
                    try await life.deleteBookBookmark(bookId: book.id, bookmarkId: existing.id)
                    cbzMarks.removeAll { $0.id == existing.id }
                } else {
                    let p1 = page + 1
                    let mark = try await life.addBookBookmark(
                        bookId: book.id, cfi: anchor, fraction: Double(p1) / Double(count), chapter: "第 \(p1) 页", excerpt: ""
                    )
                    cbzMarks.append(mark)
                }
            } catch { message = error.localizedDescription }
        case .onlineManga(let m, _, _, _):
            guard let ch = activeChapter else { return }
            let added = MangaNativeStore.shared.toggleBookmark(book: m, chapter: ch, page: page, count: count, client: life.client)
            onlineBookState = MangaNativeStore.shared.shelfById[m.id]
            life.showNotice(added ? "已加入第 \(page + 1) 页书签" : "已移除该页书签")
        }
    }
}
