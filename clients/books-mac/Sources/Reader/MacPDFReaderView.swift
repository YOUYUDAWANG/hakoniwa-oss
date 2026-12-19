import AppKit
import PDFKit
import SwiftUI
import Vision

// MARK: - PDF 辅助能力（锚点、扫描页识别、Vision OCR、异步检索）

enum MacPDFPaperTheme: String, CaseIterable, Identifiable {
    case paper = "原稿"
    case sepia = "暖纸"
    case night = "暖黑"

    var id: String { rawValue }

    var backgroundColor: NSColor {
        switch self {
        case .paper: return NSColor(red: 0.96, green: 0.95, blue: 0.93, alpha: 1)
        case .sepia: return NSColor(red: 0.94, green: 0.90, blue: 0.80, alpha: 1)
        case .night: return NSColor(red: 0.10, green: 0.095, blue: 0.09, alpha: 1)
        }
    }

    /// 传给 PDFView 的背景色：`.night` 模式下画布会经过 `.colorInvert()` + `.hueRotation(180°)`，
    /// 因此传入暖黑的补色浅底，反色旋转后恰好落在暖黑 `#1A1817`，不再把外围深底反白。
    var canvasBackgroundColor: NSColor {
        switch self {
        case .paper, .sepia:
            return backgroundColor
        case .night:
            return NSColor(red: 0.91, green: 0.905, blue: 0.90, alpha: 1)
        }
    }

    var surfaceColor: Color {
        Color(nsColor: backgroundColor)
    }
}

enum MacPDFDisplayLayout: String, CaseIterable, Identifiable {
    case singlePage = "单页"
    case continuous = "连续"
    case twoUp = "双页"

    var id: String { rawValue }

    var pdfDisplayMode: PDFDisplayMode {
        switch self {
        case .singlePage: return .singlePage
        case .continuous: return .singlePageContinuous
        case .twoUp: return .twoUp
        }
    }
}

struct MacPDFOutlineItem: Identifiable {
    let id: Int
    let label: String
    let page: Int
    let depth: Int
}

struct MacPDFSearchHit: Sendable {
    let page: Int // 0-based
    let range: NSRange
}

enum MacPDFHelper {
    static func pageFromCFI(_ cfi: String) -> Int? {
        guard cfi.hasPrefix("pdf:") else { return nil }
        let rest = cfi.dropFirst(4)
        let numStr = rest.prefix { $0.isNumber }
        return Int(numStr)
    }

    static func annotationColor(for name: String) -> NSColor {
        switch name.lowercased() {
        case "rose", "pink": return NSColor.systemPink.withAlphaComponent(0.32)
        case "mint", "green": return NSColor.systemGreen.withAlphaComponent(0.30)
        case "sky", "blue": return NSColor.systemBlue.withAlphaComponent(0.30)
        case "violet": return NSColor.systemPurple.withAlphaComponent(0.30)
        default: return NSColor(red: 0.92, green: 0.67, blue: 0.24, alpha: 0.36)
        }
    }

    static func flattenOutline(document: PDFDocument) -> [MacPDFOutlineItem] {
        guard let root = document.outlineRoot, root.numberOfChildren > 0 else { return [] }
        var out: [MacPDFOutlineItem] = []
        var nextID = 0
        func walk(_ node: PDFOutline, depth: Int) {
            for i in 0..<node.numberOfChildren {
                guard let child = node.child(at: i) else { continue }
                if let p = (child.destination ?? (child.action as? PDFActionGoTo)?.destination)?.page {
                    let pageNum = document.index(for: p) + 1
                    let title = (child.label ?? "").trimmingCharacters(in: .whitespacesAndNewlines)
                    out.append(MacPDFOutlineItem(id: nextID, label: title.isEmpty ? "第 \(pageNum) 页" : title, page: pageNum, depth: depth))
                    nextID += 1
                }
                if child.numberOfChildren > 0 {
                    walk(child, depth: depth + 1)
                }
            }
        }
        walk(root, depth: 0)
        return out
    }

    /// 区分纯空白页与扫描图页：文本层为空时缩绘采样像素方差。
    static func isLikelyScannedPage(_ page: PDFPage) -> Bool {
        let trimmed = (page.string ?? "").trimmingCharacters(in: .whitespacesAndNewlines)
        guard trimmed.isEmpty else { return false }
        let box = page.bounds(for: .mediaBox)
        guard box.width > 1 && box.height > 1 else { return false }
        let w = 48, h = 64
        var pixels = [UInt8](repeating: 255, count: w * h * 4)
        let colorSpace = CGColorSpaceCreateDeviceRGB()
        guard let ctx = CGContext(
            data: &pixels, width: w, height: h, bitsPerComponent: 8, bytesPerRow: w * 4,
            space: colorSpace, bitmapInfo: CGImageAlphaInfo.premultipliedLast.rawValue
        ) else { return false }
        ctx.setFillColor(red: 1, green: 1, blue: 1, alpha: 1)
        ctx.fill(CGRect(x: 0, y: 0, width: w, height: h))
        ctx.scaleBy(x: CGFloat(w) / box.width, y: CGFloat(h) / box.height)
        ctx.translateBy(x: -box.minX, y: -box.minY)
        page.draw(with: .mediaBox, to: ctx)

        let r0 = Int(pixels[0]), g0 = Int(pixels[1]), b0 = Int(pixels[2])
        var diffCount = 0
        for p in stride(from: 0, to: pixels.count, by: 4) {
            let delta = abs(Int(pixels[p]) - r0) + abs(Int(pixels[p + 1]) - g0) + abs(Int(pixels[p + 2]) - b0)
            if delta > 24 {
                diffCount += 1
                if diffCount >= 6 { return true }
            }
        }
        return false
    }

    nonisolated static func isLikelyScannedPage(url: URL, pageIndex: Int, password: String? = nil) -> Bool {
        guard let doc = PDFDocument(url: url) else { return false }
        if doc.isLocked, let password, !password.isEmpty {
            _ = doc.unlock(withPassword: password)
        }
        guard !doc.isLocked, let page = doc.page(at: pageIndex) else { return false }
        return isLikelyScannedPage(page)
    }

    static func search(in doc: PDFDocument, query: String, startPage: Int, previous: NSRange?, backward: Bool) -> MacPDFSearchHit? {
        guard doc.pageCount > 0 else { return nil }
        let n = doc.pageCount
        for offset in 0...n {
            let i = (startPage + (backward ? -offset : offset) + n) % n
            guard let text = doc.page(at: i)?.string as NSString? else { continue }
            var span = NSRange(location: 0, length: text.length)
            if offset == 0, let previous, NSMaxRange(previous) <= text.length {
                span = backward
                    ? NSRange(location: 0, length: previous.location)
                    : NSRange(location: NSMaxRange(previous), length: text.length - NSMaxRange(previous))
            }
            let r = text.range(of: query, options: backward ? [.caseInsensitive, .backwards] : .caseInsensitive, range: span)
            if r.location != NSNotFound { return MacPDFSearchHit(page: i, range: r) }
        }
        return nil
    }

    nonisolated static func search(url: URL, query: String, startPage: Int, previous: NSRange?, backward: Bool, password: String? = nil) async -> MacPDFSearchHit? {
        guard let doc = PDFDocument(url: url) else { return nil }
        if doc.isLocked, let password, !password.isEmpty {
            _ = doc.unlock(withPassword: password)
        }
        guard !doc.isLocked, doc.pageCount > 0 else { return nil }
        let n = doc.pageCount
        for offset in 0...n {
            if Task.isCancelled { return nil }
            let i = (startPage + (backward ? -offset : offset) + n) % n
            guard let text = doc.page(at: i)?.string as NSString? else { continue }
            var span = NSRange(location: 0, length: text.length)
            if offset == 0, let previous, NSMaxRange(previous) <= text.length {
                span = backward
                    ? NSRange(location: 0, length: previous.location)
                    : NSRange(location: NSMaxRange(previous), length: text.length - NSMaxRange(previous))
            }
            let r = text.range(of: query, options: backward ? [.caseInsensitive, .backwards] : .caseInsensitive, range: span)
            if r.location != NSNotFound { return MacPDFSearchHit(page: i, range: r) }
        }
        return nil
    }

    nonisolated static func recognizeText(url: URL, pageIndex: Int, languageHint: String, password: String? = nil) async -> [String] {
        guard let doc = PDFDocument(url: url) else { return [] }
        if doc.isLocked, let password, !password.isEmpty {
            _ = doc.unlock(withPassword: password)
        }
        guard !doc.isLocked, let page = doc.page(at: pageIndex) else { return [] }
        let box = page.bounds(for: .mediaBox)
        guard box.width > 1 && box.height > 1 else { return [] }
        let scale: CGFloat = min(2.4, 2200 / max(box.width, box.height))
        let w = max(64, Int((box.width * scale).rounded()))
        let h = max(64, Int((box.height * scale).rounded()))
        guard let ctx = CGContext(
            data: nil, width: w, height: h, bitsPerComponent: 8, bytesPerRow: 0,
            space: CGColorSpaceCreateDeviceRGB(),
            bitmapInfo: CGImageAlphaInfo.premultipliedLast.rawValue
        ) else { return [] }
        ctx.setFillColor(red: 1, green: 1, blue: 1, alpha: 1)
        ctx.fill(CGRect(x: 0, y: 0, width: w, height: h))
        ctx.scaleBy(x: CGFloat(w) / box.width, y: CGFloat(h) / box.height)
        ctx.translateBy(x: -box.minX, y: -box.minY)
        page.draw(with: .mediaBox, to: ctx)
        guard let cg = ctx.makeImage() else { return [] }

        let req = VNRecognizeTextRequest()
        req.recognitionLevel = .accurate
        req.usesLanguageCorrection = true
        let hint = languageHint.lowercased()
        if hint.hasPrefix("ja") {
            req.recognitionLanguages = ["ja-JP", "zh-Hans", "en-US"]
        } else if hint.hasPrefix("zh") {
            req.recognitionLanguages = ["zh-Hans", "zh-Hant", "en-US"]
        } else {
            req.recognitionLanguages = ["en-US", "ja-JP", "zh-Hans"]
        }
        let handler = VNImageRequestHandler(cgImage: cg, options: [:])
        do {
            try handler.perform([req])
            return (req.results ?? []).compactMap { $0.topCandidates(1).first?.string.trimmingCharacters(in: .whitespacesAndNewlines) }
                .filter { !$0.isEmpty }
        } catch {
            return []
        }
    }
}

// MARK: - AppKit PDFView 桥接

final class ReaderMacPDFView: PDFView {
    var onPageKey: ((Int) -> Bool)?
    var onEscape: (() -> Bool)?

    override func keyDown(with event: NSEvent) {
        if event.keyCode == 53, onEscape?() == true { return }
        if !event.modifierFlags.contains(.command) {
            switch event.keyCode {
            case 123, 116: // Left / PageUp
                if onPageKey?(-1) == true { return }
            case 124, 121: // Right / PageDown
                if onPageKey?(1) == true { return }
            case 49: // Space / Shift+Space
                let delta = event.modifierFlags.contains(.shift) ? -1 : 1
                if onPageKey?(delta) == true { return }
            default:
                break
            }
        }
        super.keyDown(with: event)
    }
}

private struct MacPDFCanvas: NSViewRepresentable {
    let viewer: ReaderMacPDFView
    let document: PDFDocument
    let initialPage: Int
    let layout: MacPDFDisplayLayout
    let paperTheme: MacPDFPaperTheme
    let onPageChanged: (Int) -> Void
    let onSelectionChanged: (String) -> Void
    let onPageKey: (Int) -> Bool
    let onEscape: () -> Bool

    func makeCoordinator() -> Coordinator {
        Coordinator(onPageChanged: onPageChanged, onSelectionChanged: onSelectionChanged)
    }

    func makeNSView(context: Context) -> ReaderMacPDFView {
        viewer.displayMode = layout.pdfDisplayMode
        viewer.displayDirection = .vertical
        viewer.autoScales = true
        viewer.displaysPageBreaks = true
        viewer.backgroundColor = paperTheme.canvasBackgroundColor
        viewer.onPageKey = onPageKey
        viewer.onEscape = onEscape
        if viewer.document !== document {
            viewer.document = document
            if let dest = document.page(at: max(0, min(document.pageCount - 1, initialPage - 1))) {
                viewer.go(to: dest)
            }
        }
        context.coordinator.observe(viewer)
        DispatchQueue.main.async {
            viewer.window?.makeFirstResponder(viewer)
        }
        return viewer
    }

    func updateNSView(_ view: ReaderMacPDFView, context: Context) {
        if view.displayMode != layout.pdfDisplayMode {
            view.displayMode = layout.pdfDisplayMode
        }
        view.backgroundColor = paperTheme.canvasBackgroundColor
        view.onPageKey = onPageKey
        view.onEscape = onEscape
        context.coordinator.onPageChanged = onPageChanged
        context.coordinator.onSelectionChanged = onSelectionChanged
    }

    static func dismantleNSView(_ nsView: ReaderMacPDFView, coordinator: Coordinator) {
        coordinator.stop()
    }

    final class Coordinator: NSObject {
        var onPageChanged: (Int) -> Void
        var onSelectionChanged: (String) -> Void
        private var tokens: [NSObjectProtocol] = []

        init(onPageChanged: @escaping (Int) -> Void, onSelectionChanged: @escaping (String) -> Void) {
            self.onPageChanged = onPageChanged
            self.onSelectionChanged = onSelectionChanged
        }

        func observe(_ viewer: PDFView) {
            stop()
            let nc = NotificationCenter.default
            tokens.append(nc.addObserver(forName: .PDFViewPageChanged, object: viewer, queue: .main) { [weak self, weak viewer] _ in
                guard let self, let viewer, let doc = viewer.document, let cur = viewer.currentPage else { return }
                self.onPageChanged(doc.index(for: cur) + 1)
            })
            tokens.append(nc.addObserver(forName: .PDFViewSelectionChanged, object: viewer, queue: .main) { [weak self, weak viewer] _ in
                guard let self, let viewer else { return }
                let text = (viewer.currentSelection?.string ?? "").trimmingCharacters(in: .whitespacesAndNewlines)
                self.onSelectionChanged(text)
            })
        }

        func stop() {
            let nc = NotificationCenter.default
            for t in tokens { nc.removeObserver(t) }
            tokens.removeAll()
        }
    }
}

// MARK: - Mac 原生 PDF 阅读器

struct MacPDFReaderView: View {
    @Environment(ShuxiModel.self) private var life
    let book: LibraryBook

    @State private var viewer = ReaderMacPDFView()
    @State private var document: PDFDocument?
    @State private var fileURL: URL?
    @State private var outline: [MacPDFOutlineItem] = []

    @State private var loading = true
    @State private var locked = false
    @State private var password = ""
    @State private var unlockedPassword: String?
    @State private var passwordError: String?
    @State private var failure: String?
    @State private var notice: String?

    @State private var page = 1
    @State private var pageCount = 0
    @State private var initialPage = 1
    @State private var scrubbing = false
    @State private var scrubPage: Double = 1
    @State private var scrubOriginPage: Int?
    @State private var layout: MacPDFDisplayLayout = {
        if let raw = UserDefaults.standard.string(forKey: "example.com.pdf.layout"),
           let saved = MacPDFDisplayLayout(rawValue: raw) {
            return saved
        }
        return .continuous
    }()
    @State private var paperTheme: MacPDFPaperTheme = {
        if let raw = UserDefaults.standard.string(forKey: "example.com.pdf.theme"),
           let saved = MacPDFPaperTheme(rawValue: raw) {
            return saved
        }
        return .paper
    }()

    @State private var highlights: [BookHighlight] = []
    @State private var bookmarks: [BookBookmark] = []
    @State private var selectedText = ""
    @State private var editingHighlight: BookHighlight?
    @State private var coReadingQuestion: MacReadingQuestion?
    @State private var currentPageScanned = false
    @State private var scannedCache: [Int: Bool] = [:]
    @State private var scannedCheckTask: Task<Void, Never>?

    @State private var showingSidePanel = false
    @State private var sideTab: SideTab = .toc
    @State private var showingSettings = false
    @State private var searchActive = false
    @State private var searchQuery = ""
    @State private var searchMatch: PDFSelection?
    @State private var searchTask: Task<Void, Never>?
    @FocusState private var searchFieldFocused: Bool

    @State private var lookupLoading = false
    @State private var lookupSurface = ""
    @State private var lookupEntry: BookLookupEntry?
    @State private var lookupSource = ""
    @State private var lookupReason: String?
    @State private var lookupTask: Task<Void, Never>?

    @State private var showingOCR = false
    @State private var ocrLoading = false
    @State private var ocrLines: [String] = []

    @State private var backOriginPage: Int?
    @State private var remoteCandidate: BookReadingState?
    @State private var startedAt = Date()
    @State private var lastInteractionAt = Date()
    @State private var clockPaused = false
    @State private var saveTask: Task<Void, Never>?
    @State private var noticeTask: Task<Void, Never>?

    private static let idleCutoff: TimeInterval = 5 * 60

    private enum SideTab: String, CaseIterable {
        case toc = "目录"
        case notes = "划线"
        case bookmarks = "书签"
    }

    private var anchor: String { "pdf:\(page)" }
    private var currentBookmark: BookBookmark? { bookmarks.first { $0.cfi == anchor } }

    private var activeRemoteConflict: BookReadingState? {
        if let conflict = life.books.pendingConflict, conflict.bookId == book.id {
            return conflict.remote
        }
        return remoteCandidate
    }

    var body: some View {
        GeometryReader { geo in
            ZStack {
                paperTheme.surfaceColor.ignoresSafeArea()

                if let document, !locked {
                    MacPDFCanvas(
                        viewer: viewer,
                        document: document,
                        initialPage: initialPage,
                        layout: layout,
                        paperTheme: paperTheme,
                        onPageChanged: handlePageChanged,
                        onSelectionChanged: { selectedText = $0 },
                        onPageKey: { delta in
                            guard !searchActive, editingHighlight == nil, !showingOCR else { return false }
                            if layout == .continuous { return false }
                            let step = layout == .twoUp ? delta * 2 : delta
                            goToPage(page + step, recordBack: false)
                            return true
                        },
                        onEscape: dismissTopOverlay
                    )
                    .colorInvert(enabled: paperTheme == .night)
                    .hueRotation(paperTheme == .night ? .degrees(180) : .zero)
                    .overlay {
                        if paperTheme == .sepia {
                            Color(red: 0.93, green: 0.87, blue: 0.72)
                                .opacity(0.24)
                                .blendMode(.multiply)
                                .allowsHitTesting(false)
                        }
                    }
                } else if locked {
                    lockedOverlay
                } else if let failure {
                    failureOverlay(failure)
                } else {
                    VStack(spacing: 12) {
                        if let prog = life.books.downloadProgress[book.id], prog > 0.01 {
                            ProgressView(value: prog)
                                .frame(width: 240)
                            Text("正在下载 PDF \(Int((prog * 100).rounded()))%")
                                .font(.system(size: 13))
                                .foregroundStyle(MacShuxiTheme.labelSecondary)
                        } else {
                            ProgressView()
                            Text("正在打开 PDF…")
                                .font(.system(size: 13))
                                .foregroundStyle(MacShuxiTheme.labelSecondary)
                        }
                    }
                    .frame(maxWidth: .infinity, maxHeight: .infinity)
                }

                VStack(spacing: 8) {
                    if let remote = activeRemoteConflict {
                        remoteBanner(remote, maxWidth: min(560, max(320, geo.size.width - 48)))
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
                    if document != nil, !locked, pageCount > 0 {
                        bottomStatus
                            .padding(.bottom, 12)
                    }
                }

                if !selectedText.isEmpty {
                    let cardWidth = min(336, max(260, geo.size.width - 40))
                    selectionCard(width: cardWidth)
                        .frame(maxWidth: .infinity, maxHeight: .infinity, alignment: .bottom)
                        .padding(.bottom, 62)
                }

                if lookupLoading || lookupEntry != nil || lookupReason != nil {
                    let cardWidth = min(360, max(260, geo.size.width - 48))
                    lookupCard(width: cardWidth)
                        .frame(maxWidth: .infinity, maxHeight: .infinity, alignment: .top)
                        .padding(.top, 16)
                }

                if showingSidePanel {
                    ZStack(alignment: .leading) {
                        Color.black.opacity(0.08)
                            .ignoresSafeArea()
                            .onTapGesture {
                                withAnimation(.easeOut(duration: 0.16)) { showingSidePanel = false }
                            }
                        sidePanel
                            .frame(width: min(320, max(250, geo.size.width * 0.34)))
                            .background(.regularMaterial)
                            .shadow(color: .black.opacity(0.14), radius: 18, x: 4, y: 0)
                    }
                    .transition(.opacity)
                }

                if searchActive {
                    searchBar(width: min(430, max(300, geo.size.width - 32)))
                        .frame(maxWidth: .infinity, maxHeight: .infinity, alignment: .top)
                        .padding(.top, 16)
                }
            }
        }
        .preferredColorScheme(paperTheme == .night ? .dark : .light)
        .navigationTitle(book.displayTitle)
        .toolbar { pdfToolbar }
        .background { keyboardHooks }
        .onChange(of: layout) { _, next in
            UserDefaults.standard.set(next.rawValue, forKey: "example.com.pdf.layout")
        }
        .onChange(of: paperTheme) { _, next in
            UserDefaults.standard.set(next.rawValue, forKey: "example.com.pdf.theme")
        }
        .onChange(of: searchActive) { _, active in
            if active {
                Task { @MainActor in searchFieldFocused = true }
            }
        }
        .onChange(of: life.books.ttsPlayer.activeChapterIndex) { _, _ in
            syncPDFToActiveTTS()
        }
        .onChange(of: life.books.ttsPlayer.currentSentenceIndex) { _, _ in
            syncPDFToActiveTTS()
        }
        .onChange(of: life.books.ttsPlayer.isDramaStagePresented) { _, presented in
            if !presented { syncPDFToActiveTTS() }
        }
        .onChange(of: life.books.pendingJump?.cfi) { _, _ in
            guard document != nil, !locked,
                  let cfi = life.consumePendingJump(for: book.id),
                  let targetPage = MacPDFHelper.pageFromCFI(cfi) else { return }
            goToPage(targetPage, recordBack: true)
        }
        .task { await loadPDF() }
        .sheet(item: $editingHighlight) { hl in
            MacHighlightEditor(highlight: hl) { note, color in
                Task { await saveHighlight(hl, note: note, color: color) }
            } onDelete: {
                Task { await deleteHighlight(hl) }
            }
        }
        .sheet(isPresented: $showingOCR) { ocrSheet }
        .sheet(item: $coReadingQuestion) { question in
            MacCoReadingSheet(question: question)
        }
        .onReceive(NotificationCenter.default.publisher(for: .shuxiWillTerminateFlushReaders)) { _ in
            reportProgress()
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

    // MARK: - 快捷键与工具栏

    private var keyboardHooks: some View {
        Group {
            Button("") { zoom(by: 1.15) }.keyboardShortcut("+", modifiers: [.command])
            Button("") { zoom(by: 1.15) }.keyboardShortcut("=", modifiers: [.command])
            Button("") { zoom(by: 1 / 1.15) }.keyboardShortcut("-", modifiers: [.command])
            Button("") { viewer.autoScales = true }.keyboardShortcut("0", modifiers: [.command])
            Button("") { Task { await toggleBookmark() } }.keyboardShortcut("d", modifiers: [.command])
            Button("") {
                if searchActive { find(backward: false) }
            }.keyboardShortcut("g", modifiers: [.command])
            Button("") {
                if searchActive { find(backward: true) }
            }.keyboardShortcut("g", modifiers: [.command, .shift])
            Button("") {
                if let origin = backOriginPage {
                    backOriginPage = nil
                    goToPage(origin, recordBack: false)
                }
            }.keyboardShortcut("[", modifiers: [.command])
            Button("") { _ = dismissTopOverlay() }.keyboardShortcut(.escape, modifiers: [])
        }
        .labelsHidden()
        .opacity(0)
        .frame(width: 0, height: 0)
        .allowsHitTesting(false)
    }

    @ToolbarContentBuilder
    private var pdfToolbar: some ToolbarContent {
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
                    goToPage(origin, recordBack: false)
                } label: {
                    Label("返回第 \(origin) 页", systemImage: "arrow.uturn.backward")
                }
            }
        }
        ToolbarItemGroup(placement: .primaryAction) {
            Button {
                withAnimation(.easeOut(duration: 0.16)) { showingSidePanel.toggle() }
            } label: {
                Label("目录与笔记", systemImage: "sidebar.left")
            }
            .disabled(document == nil)

            Button {
                searchActive.toggle()
                if !searchActive { clearSearch() }
            } label: {
                Label("搜索", systemImage: "magnifyingglass")
            }
            .keyboardShortcut("f", modifiers: [.command])
            .disabled(document == nil)

            if currentPageScanned {
                Button {
                    runOCR()
                } label: {
                    Label("识字查词", systemImage: "text.viewfinder")
                }
                .help("识别当前扫描页文字")
            }

            Button {
                Task { await toggleBookmark() }
            } label: {
                Label("书签", systemImage: currentBookmark == nil ? "bookmark" : "bookmark.fill")
            }
            .disabled(document == nil || pageCount == 0)

            Button {
                startListening()
            } label: {
                let active = life.books.ttsPlayer.isPlayingBook(book.id) && life.books.ttsPlayer.isPlaying
                Label(active ? "暂停听读" : "听读", systemImage: active ? "pause.circle" : "headphones")
            }
            .disabled(document == nil || pageCount == 0)

            Button {
                askXiaoxia(quote: selectedText)
            } label: {
                Label("问小夏", systemImage: "bubble.left.and.text.bubble.right")
            }
            .disabled(document == nil || life.client == nil || book.id <= 0)

            Button {
                showingSettings.toggle()
            } label: {
                Label("显示设置", systemImage: "doc.plaintext")
            }
            .popover(isPresented: $showingSettings, arrowEdge: .bottom) {
                settingsPopover
            }
        }
    }

    private var settingsPopover: some View {
        VStack(alignment: .leading, spacing: 14) {
            VStack(alignment: .leading, spacing: 8) {
                Text("纸色")
                    .font(.system(size: 11.5, weight: .semibold))
                    .foregroundStyle(MacShuxiTheme.labelSecondary)
                HStack(spacing: 8) {
                    ForEach(MacPDFPaperTheme.allCases) { item in
                        let selected = paperTheme == item
                        let fg: Color = item == .night ? Color(white: 0.92) : Color(red: 28 / 255, green: 27 / 255, blue: 25 / 255)
                        Button { paperTheme = item } label: {
                            VStack(spacing: 3) {
                                Text("Aa")
                                    .font(.system(size: 15, weight: .semibold, design: .serif))
                                    .foregroundStyle(fg)
                                Text(item.rawValue)
                                    .font(.system(size: 10.5, weight: selected ? .semibold : .regular))
                                    .foregroundStyle(fg.opacity(0.75))
                            }
                            .frame(maxWidth: .infinity)
                            .padding(.vertical, 8)
                            .background(item.surfaceColor, in: RoundedRectangle(cornerRadius: 10, style: .continuous))
                            .overlay(
                                RoundedRectangle(cornerRadius: 10, style: .continuous)
                                    .strokeBorder(selected ? MacShuxiTheme.accentAdaptive : Color.primary.opacity(0.12), lineWidth: selected ? 1.8 : 0.6)
                            )
                        }
                        .buttonStyle(.plain)
                    }
                }
            }

            Divider().opacity(0.28)

            HStack {
                Text("排布")
                    .font(.system(size: 12, weight: .medium))
                    .foregroundStyle(MacShuxiTheme.labelSecondary)
                Spacer()
                Picker("", selection: $layout) {
                    ForEach(MacPDFDisplayLayout.allCases) { item in
                        Text(item.rawValue).tag(item)
                    }
                }
                .pickerStyle(.segmented)
                .labelsHidden()
                .frame(width: 174)
            }
            HStack {
                Text("缩放")
                    .font(.system(size: 12, weight: .medium))
                    .foregroundStyle(MacShuxiTheme.labelSecondary)
                Spacer()
                HStack(spacing: 8) {
                    Button("-") { zoom(by: 1 / 1.15) }.frame(width: 30)
                    Button("适应窗口") { viewer.autoScales = true }
                    Button("+") { zoom(by: 1.15) }.frame(width: 30)
                }
            }
        }
        .padding(16)
        .frame(width: 286)
    }

    // MARK: - 覆盖层组件

    private var bottomStatus: some View {
        let activePage = scrubbing ? min(pageCount, max(1, Int(scrubPage.rounded()))) : page
        let pct = Int((Double(activePage) / Double(max(1, pageCount)) * 100).rounded())
        return HStack(spacing: 10) {
            Button { goToPage(page - 1, recordBack: false) } label: {
                Image(systemName: "chevron.left")
                    .font(.system(size: 11, weight: .semibold))
                    .frame(width: 22, height: 22)
                    .contentShape(Rectangle())
            }
            .buttonStyle(.plain)
            .disabled(page <= 1)

            Text("\(activePage) / \(pageCount)")
                .font(.system(size: 11.5, weight: .medium, design: .monospaced))
                .foregroundStyle(MacShuxiTheme.label)
                .frame(minWidth: 58, alignment: .leading)

            if pageCount > 1 {
                MacSlimScrubber(
                    value: Binding(
                        get: { scrubbing ? scrubPage : Double(page) },
                        set: { scrubPage = $0 }
                    ),
                    range: 1...Double(max(2, pageCount)),
                    trackColor: Color.primary.opacity(0.14),
                    fillColor: MacShuxiTheme.accentAdaptive,
                    thumbColor: paperTheme == .night ? Color(white: 0.94) : .white,
                    onEditingChanged: { editing in
                        if editing {
                            scrubOriginPage = page
                            scrubPage = Double(page)
                            scrubbing = true
                        } else if scrubbing {
                            scrubbing = false
                            let target = min(pageCount, max(1, Int(scrubPage.rounded())))
                            if let origin = scrubOriginPage, abs(target - origin) >= 2 {
                                backOriginPage = origin
                            }
                            scrubOriginPage = nil
                            goToPage(target, recordBack: false)
                        }
                    }
                )
                .frame(width: 176)
            }

            Button { goToPage(page + 1, recordBack: false) } label: {
                Image(systemName: "chevron.right")
                    .font(.system(size: 11, weight: .semibold))
                    .frame(width: 22, height: 22)
                    .contentShape(Rectangle())
            }
            .buttonStyle(.plain)
            .disabled(page >= pageCount)

            Text("\(pct)%")
                .font(.system(size: 11, weight: .medium, design: .monospaced))
                .frame(minWidth: 32, alignment: .trailing)

            if currentPageScanned {
                Text("扫描页")
                    .font(.system(size: 10, weight: .medium))
                    .foregroundStyle(MacShuxiTheme.accentAdaptive)
                    .padding(.horizontal, 6)
                    .padding(.vertical, 2)
                    .background(MacShuxiTheme.accentAdaptive.opacity(0.14), in: Capsule())
            }
        }
        .font(.system(size: 11))
        .foregroundStyle(MacShuxiTheme.labelSecondary)
        .padding(.horizontal, 14)
        .padding(.vertical, 6)
        .background(.regularMaterial, in: Capsule())
        .overlay(Capsule().strokeBorder(Color.primary.opacity(0.08), lineWidth: 0.5))
    }

    private func remoteBanner(_ remote: BookReadingState, maxWidth: CGFloat) -> some View {
        let remotePage = MacPDFHelper.pageFromCFI(remote.cfi)
        let detail = remotePage.map { "另一台设备读到了第 \($0) 页，要跳过去吗？" }
            ?? (remote.chapterTitle.isEmpty ? "要跳到另一台设备的位置吗？" : "要跳到「\(remote.chapterTitle)」吗？")
        return HStack(spacing: 12) {
            Image(systemName: "arrow.triangle.2.circlepath")
                .foregroundStyle(MacShuxiTheme.accentAdaptive)
            VStack(alignment: .leading, spacing: 2) {
                Text("另一台设备读到了别处")
                    .font(.system(size: 13, weight: .semibold))
                    .foregroundStyle(MacShuxiTheme.label)
                Text(detail)
                    .font(.system(size: 12))
                    .foregroundStyle(MacShuxiTheme.labelSecondary)
            }
            Spacer()
            Button("留在这里") { stayHere() }
                .buttonStyle(.bordered)
            Button { jumpToRemote(remote) } label: {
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

    private var lockedOverlay: some View {
        VStack(spacing: 14) {
            Image(systemName: "lock.doc")
                .font(.system(size: 34, weight: .light))
                .foregroundStyle(MacShuxiTheme.accentAdaptive)
            Text("这份 PDF 需要密码")
                .font(.system(size: 18, weight: .semibold))
            SecureField("输入 PDF 密码", text: $password)
                .textFieldStyle(.roundedBorder)
                .frame(width: 240)
                .onSubmit(unlockPDF)
            if let passwordError {
                Text(passwordError)
                    .font(.system(size: 12))
                    .foregroundStyle(MacShuxiTheme.rose)
            }
            Button { unlockPDF() } label: {
                Text("解锁")
                    .font(.system(size: 13, weight: .semibold))
                    .foregroundStyle(MacShuxiTheme.primaryButtonFg)
                    .padding(.horizontal, 18)
                    .padding(.vertical, 7)
                    .background(MacShuxiTheme.primaryButtonBg, in: Capsule())
            }
            .buttonStyle(.plain)
        }
        .frame(maxWidth: .infinity, maxHeight: .infinity)
    }

    private func failureOverlay(_ text: String) -> some View {
        VStack(spacing: 14) {
            Image(systemName: "exclamationmark.triangle")
                .font(.system(size: 34, weight: .light))
                .foregroundStyle(MacShuxiTheme.accentAdaptive)
            Text("这份 PDF 暂时打不开")
                .font(.system(size: 18, weight: .semibold))
            Text(text)
                .font(.system(size: 13))
                .foregroundStyle(MacShuxiTheme.labelSecondary)
                .frame(maxWidth: 420)
                .multilineTextAlignment(.center)
            HStack(spacing: 10) {
                Button("重试") { Task { await loadPDF() } }
                if book.id > 0, life.client != nil {
                    Button("重新下载") {
                        life.books.local.deleteLocal(bookId: book.id, ext: book.readerExt)
                        Task { await loadPDF() }
                    }
                }
                Button("回书架") { life.books.activeReader = nil }
            }
        }
        .frame(maxWidth: .infinity, maxHeight: .infinity)
    }

    private func selectionCard(width: CGFloat) -> some View {
        VStack(spacing: 0) {
            HStack(spacing: 12) {
                ForEach(BookHighlight.colors, id: \.self) { color in
                    Button {
                        Task { await createHighlight(color: color, openEditor: false) }
                    } label: {
                        Circle()
                            .fill(MacShuxiTheme.highlight(color))
                            .frame(width: 18, height: 18)
                            .overlay(Circle().strokeBorder(Color.primary.opacity(0.14), lineWidth: 0.6))
                    }
                    .buttonStyle(.plain)
                    .help("轻点即划")
                }
                Spacer(minLength: 8)
                Button {
                    viewer.clearSelection()
                    selectedText = ""
                } label: {
                    Image(systemName: "xmark")
                        .font(.system(size: 11, weight: .semibold))
                        .foregroundStyle(MacShuxiTheme.labelSecondary)
                }
                .buttonStyle(.plain)
            }
            .padding(.horizontal, 14)
            .padding(.vertical, 9)

            Divider().opacity(0.25)

            HStack(spacing: 4) {
                pdfSelectionButton("查词") { lookup(surface: selectedText) }
                pdfSelectionButton("想法") { Task { await createHighlight(color: "amber", openEditor: true) } }
                pdfSelectionButton("复制") {
                    NSPasteboard.general.clearContents()
                    NSPasteboard.general.setString(selectedText, forType: .string)
                    viewer.clearSelection()
                    selectedText = ""
                    showNotice("已复制选中文字")
                }
                if life.client != nil, book.id > 0 {
                    pdfSelectionButton("问小夏") { askXiaoxia(quote: selectedText) }
                }
            }
            .padding(.horizontal, 8)
            .padding(.vertical, 6)
        }
        .frame(width: width)
        .background(.regularMaterial, in: RoundedRectangle(cornerRadius: 15, style: .continuous))
        .overlay(
            RoundedRectangle(cornerRadius: 15, style: .continuous)
                .strokeBorder(Color.primary.opacity(0.10), lineWidth: 0.5)
        )
        .shadow(color: .black.opacity(0.18), radius: 18, x: 0, y: 8)
    }

    private func pdfSelectionButton(_ title: String, action: @escaping () -> Void) -> some View {
        Button(action: action) {
            Text(title)
                .font(.system(size: 12.5, weight: .medium))
                .foregroundStyle(MacShuxiTheme.label)
                .padding(.horizontal, 10)
                .padding(.vertical, 5)
                .contentShape(Rectangle())
        }
        .buttonStyle(.plain)
    }

    private func lookupCard(width: CGFloat) -> some View {
        VStack(alignment: .leading, spacing: 8) {
            HStack(alignment: .top) {
                if lookupLoading {
                    HStack(spacing: 8) {
                        ProgressView().controlSize(.small)
                        Text("正在查「\(lookupSurface)」…")
                            .font(.system(size: 13))
                            .foregroundStyle(MacShuxiTheme.labelSecondary)
                    }
                } else if let entry = lookupEntry {
                    VStack(alignment: .leading, spacing: 4) {
                        HStack(alignment: .firstTextBaseline, spacing: 8) {
                            Text(entry.surface)
                                .font(.system(size: 17, weight: .semibold, design: .serif))
                            if !entry.reading.isEmpty, entry.reading != entry.surface {
                                Text(entry.reading)
                                    .font(.system(size: 12))
                                    .foregroundStyle(MacShuxiTheme.labelSecondary)
                            }
                            if !lookupSource.isEmpty {
                                Text(lookupSource)
                                    .font(.system(size: 10))
                                    .foregroundStyle(MacShuxiTheme.labelSecondary)
                            }
                        }
                        if !entry.l1WithoutReadingPrefix.isEmpty {
                            Text(entry.l1WithoutReadingPrefix)
                                .font(.system(size: 13, weight: .medium))
                                .foregroundStyle(MacShuxiTheme.label)
                                .fixedSize(horizontal: false, vertical: true)
                        }
                        if !entry.l2.isEmpty {
                            Text(entry.l2)
                                .font(.system(size: 12))
                                .foregroundStyle(MacShuxiTheme.labelSecondary)
                                .fixedSize(horizontal: false, vertical: true)
                        }
                    }
                } else if let reason = lookupReason {
                    Text(reason)
                        .font(.system(size: 12.5))
                        .foregroundStyle(MacShuxiTheme.labelSecondary)
                }
                Spacer(minLength: 8)
                Button { dismissLookup() } label: {
                    Image(systemName: "xmark")
                        .font(.system(size: 11, weight: .semibold))
                }
                .buttonStyle(.plain)
            }
        }
        .padding(14)
        .frame(width: width)
        .background(.regularMaterial, in: RoundedRectangle(cornerRadius: 14, style: .continuous))
        .shadow(color: .black.opacity(0.16), radius: 14, x: 0, y: 6)
    }

    private var sidePanel: some View {
        VStack(alignment: .leading, spacing: 0) {
            Picker("", selection: $sideTab) {
                ForEach(SideTab.allCases, id: \.self) { t in
                    Text(t.rawValue).tag(t)
                }
            }
            .pickerStyle(.segmented)
            .labelsHidden()
            .padding(12)
            Divider().opacity(0.35)
            ScrollView {
                LazyVStack(alignment: .leading, spacing: 4) {
                    switch sideTab {
                    case .toc:
                        if outline.isEmpty {
                            Text("这份 PDF 没有内嵌目录")
                                .font(.system(size: 13))
                                .foregroundStyle(MacShuxiTheme.labelSecondary)
                                .padding(16)
                        } else {
                            ForEach(outline) { item in
                                Button {
                                    goToPage(item.page, recordBack: true)
                                    showingSidePanel = false
                                } label: {
                                    HStack {
                                        Text(item.label)
                                            .font(.system(size: 13))
                                            .lineLimit(2)
                                            .padding(.leading, CGFloat(min(4, item.depth)) * 12)
                                        Spacer()
                                        Text("\(item.page)")
                                            .font(.system(size: 11, design: .monospaced))
                                            .foregroundStyle(MacShuxiTheme.labelSecondary)
                                    }
                                    .padding(.horizontal, 12)
                                    .padding(.vertical, 7)
                                    .contentShape(Rectangle())
                                }
                                .buttonStyle(.plain)
                            }
                        }
                    case .notes:
                        if highlights.isEmpty {
                            Text("选中文字即可划线、记想法")
                                .font(.system(size: 13))
                                .foregroundStyle(MacShuxiTheme.labelSecondary)
                                .padding(16)
                        } else {
                            ForEach(highlights) { hl in
                                let p = MacPDFHelper.pageFromCFI(hl.cfi) ?? 1
                                Button {
                                    goToPage(p, recordBack: true)
                                    editingHighlight = hl
                                } label: {
                                    VStack(alignment: .leading, spacing: 4) {
                                        Text(hl.quote)
                                            .font(.system(size: 13, design: .serif))
                                            .lineLimit(3)
                                        if !hl.note.isEmpty {
                                            Text(hl.note)
                                                .font(.system(size: 12))
                                                .foregroundStyle(MacShuxiTheme.labelSecondary)
                                                .lineLimit(2)
                                        }
                                        Text("第 \(p) 页")
                                            .font(.system(size: 11))
                                            .foregroundStyle(MacShuxiTheme.labelSecondary)
                                    }
                                    .frame(maxWidth: .infinity, alignment: .leading)
                                    .padding(.horizontal, 12)
                                    .padding(.vertical, 8)
                                }
                                .buttonStyle(.plain)
                                Divider().opacity(0.2)
                            }
                        }
                    case .bookmarks:
                        if bookmarks.isEmpty {
                            Text("按 ⌘D 为当前页折一枚书签")
                                .font(.system(size: 13))
                                .foregroundStyle(MacShuxiTheme.labelSecondary)
                                .padding(16)
                        } else {
                            ForEach(bookmarks.sorted { $0.fraction < $1.fraction }) { mark in
                                let p = MacPDFHelper.pageFromCFI(mark.cfi) ?? 1
                                Button {
                                    goToPage(p, recordBack: true)
                                    showingSidePanel = false
                                } label: {
                                    HStack {
                                        Text(mark.chapterTitle.isEmpty ? "第 \(p) 页" : mark.chapterTitle)
                                            .font(.system(size: 13))
                                        Spacer()
                                        Text("第 \(p) 页")
                                            .font(.system(size: 11, design: .monospaced))
                                            .foregroundStyle(MacShuxiTheme.labelSecondary)
                                    }
                                    .padding(.horizontal, 12)
                                    .padding(.vertical, 7)
                                }
                                .buttonStyle(.plain)
                            }
                        }
                    }
                }
            }
        }
    }

    private func searchBar(width: CGFloat) -> some View {
        HStack(spacing: 8) {
            Image(systemName: "magnifyingglass")
                .foregroundStyle(MacShuxiTheme.labelSecondary)
            TextField("在 PDF 中搜索文字", text: $searchQuery)
                .textFieldStyle(.plain)
                .focused($searchFieldFocused)
                .onSubmit { find(backward: false) }
            Button { find(backward: true) } label: { Image(systemName: "chevron.up") }
                .buttonStyle(.plain)
                .disabled(searchQuery.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty)
            Button { find(backward: false) } label: { Image(systemName: "chevron.down") }
                .buttonStyle(.plain)
                .disabled(searchQuery.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty)
            Button { clearSearch() } label: { Image(systemName: "xmark") }
                .buttonStyle(.plain)
        }
        .padding(.horizontal, 14)
        .padding(.vertical, 9)
        .frame(width: width)
        .background(.regularMaterial, in: RoundedRectangle(cornerRadius: 12, style: .continuous))
        .shadow(color: .black.opacity(0.14), radius: 14, x: 0, y: 6)
    }

    private var ocrSheet: some View {
        VStack(alignment: .leading, spacing: 14) {
            HStack {
                Text("第 \(page) 页识字结果")
                    .font(.system(size: 16, weight: .semibold))
                Spacer()
                Button("复制全部") {
                    NSPasteboard.general.clearContents()
                    NSPasteboard.general.setString(ocrLines.joined(separator: "\n"), forType: .string)
                    showNotice("已复制识别文本")
                }
                .disabled(ocrLines.isEmpty)
                Button("关闭") { showingOCR = false }
                    .keyboardShortcut(.cancelAction)
            }
            if ocrLoading {
                HStack(spacing: 10) {
                    ProgressView().controlSize(.small)
                    Text("正在识别本页文字…")
                        .foregroundStyle(MacShuxiTheme.labelSecondary)
                }
                .frame(maxWidth: .infinity, minHeight: 200)
            } else if ocrLines.isEmpty {
                Text("本页没有识别出可读文字。")
                    .foregroundStyle(MacShuxiTheme.labelSecondary)
                    .frame(maxWidth: .infinity, minHeight: 160)
            } else {
                ScrollView {
                    VStack(alignment: .leading, spacing: 8) {
                        ForEach(Array(ocrLines.enumerated()), id: \.offset) { _, line in
                            HStack(alignment: .top, spacing: 8) {
                                Text(line)
                                    .font(.system(size: 14, design: .serif))
                                    .textSelection(.enabled)
                                    .frame(maxWidth: .infinity, alignment: .leading)
                                Button("查词") {
                                    showingOCR = false
                                    lookup(surface: line)
                                }
                                .controlSize(.small)
                                if life.client != nil, book.id > 0 {
                                    Button("问小夏") {
                                        showingOCR = false
                                        askXiaoxia(quote: line)
                                    }
                                    .controlSize(.small)
                                }
                            }
                            Divider().opacity(0.25)
                        }
                    }
                }
            }
        }
        .padding(20)
        .frame(width: 520, height: 420)
    }

    // MARK: - 加载与同步逻辑

    private func loadPDF() async {
        loading = true
        failure = nil
        locked = false
        do {
            let localEnv = life.localBookReading(book)
            highlights = localEnv.highlights
            bookmarks = localEnv.bookmarks
            let url = try await life.ensureBookLocal(book)
            fileURL = url
            guard let doc = PDFDocument(url: url) else {
                throw BookLocalError.badSignature("pdf")
            }
            document = doc
            if doc.isLocked {
                locked = true
                loading = false
                return
            }
            finishOpen(doc: doc, localEnv: localEnv)
            if book.id > 0 {
                Task { await refreshRemote(before: localEnv.state) }
            }
        } catch {
            loading = false
            failure = error.localizedDescription
        }
    }

    private func unlockPDF() {
        guard let doc = document else { return }
        if doc.unlock(withPassword: password) {
            unlockedPassword = password
            passwordError = nil
            locked = false
            finishOpen(doc: doc, localEnv: life.localBookReading(book))
        } else {
            passwordError = "密码不正确，请重试"
        }
    }

    private func finishOpen(doc: PDFDocument, localEnv: BookReadingEnvelope) {
        pageCount = doc.pageCount
        outline = MacPDFHelper.flattenOutline(document: doc)
        let jumpCFI = life.consumePendingJump(for: book.id)
        let savedPage = jumpCFI.flatMap { MacPDFHelper.pageFromCFI($0) }
            ?? MacPDFHelper.pageFromCFI(localEnv.state.cfi)
            ?? (localEnv.state.fraction > 0 ? max(1, Int((localEnv.state.fraction * Double(pageCount)).rounded())) : 1)
        let clamped = min(max(1, savedPage), max(1, pageCount))
        initialPage = clamped
        page = clamped
        let now = Date()
        startedAt = now
        lastInteractionAt = now
        clockPaused = false
        applyCrossDeviceHighlights(doc: doc)
        updateScannedFlag(doc: doc, pageNum: clamped)
        loading = false
    }

    private func syncPDFToActiveTTS() {
        let tts = life.books.ttsPlayer
        guard document != nil, !locked, pageCount > 0,
              tts.isPlayingBook(book.id), !tts.isDramaStagePresented else { return }
        let targetPage = tts.activeChapterIndex + 1
        if targetPage >= 1, targetPage <= pageCount, targetPage != page {
            goToPage(targetPage, recordBack: false)
        }
        guard let sent = tts.currentSentence,
              let pg = document?.page(at: max(0, min(pageCount - 1, tts.activeChapterIndex))),
              let pStr = pg.string as NSString? else { return }
        let needle = String(sent.text.prefix(24))
        guard !needle.isEmpty else { return }
        let r = pStr.range(of: needle)
        if r.location != NSNotFound, let sel = pg.selection(for: r) {
            viewer.setCurrentSelection(sel, animate: true)
        }
    }

    private func startListening() {
        let player = life.books.ttsPlayer
        if player.isPlayingBook(book.id) {
            player.togglePlayPause()
            return
        }
        let targetIdx = max(0, page - 1)
        Task { @MainActor in
            let ok = await player.start(book: book, chapterIndex: targetIdx, life: life)
            if !ok {
                showNotice(player.statusMessage ?? "这一页像扫描版，可先点顶部「识字查词」")
            }
        }
    }

    private func askXiaoxia(quote rawQuote: String) {
        let quote = rawQuote.trimmingCharacters(in: .whitespacesAndNewlines)
        let ch = "第 \(page) 页"
        let prefill = quote.isEmpty
            ? "我在读《\(book.displayTitle)》「\(ch)」，想和你聊聊"
            : "我在读《\(book.displayTitle)》「\(ch)」，读到这一段想和你聊聊：\n「\(String(quote.prefix(240)))」"
        viewer.clearSelection()
        selectedText = ""
        coReadingQuestion = MacReadingQuestion(
            bookId: book.id,
            bookTitle: book.displayTitle,
            chapter: ch,
            quote: quote,
            initialPrefill: prefill
        )
    }

    private func refreshRemote(before: BookReadingState) async {
        guard let fresh = await life.remoteBookReading(book) else { return }
        highlights = fresh.highlights
        bookmarks = fresh.bookmarks
        if let doc = document {
            applyCrossDeviceHighlights(doc: doc)
        }
        let localDate = BookReadingState.readDate(before.lastReadAt)
        let remoteDate = BookReadingState.readDate(fresh.state.lastReadAt)
        let remotePage = MacPDFHelper.pageFromCFI(fresh.state.cfi) ?? 0
        if remoteDate.timeIntervalSince(localDate) > 2, remotePage > 0, remotePage != page {
            remoteCandidate = fresh.state
            life.books.pendingConflict = (bookId: book.id, remote: fresh.state)
        }
    }

    private func handlePageChanged(_ newPage: Int) {
        guard pageCount > 0 else { return }
        lastInteractionAt = Date()
        let clamped = min(max(1, newPage), pageCount)
        if clamped != page {
            page = clamped
            if let doc = document {
                updateScannedFlag(doc: doc, pageNum: clamped)
            }
            scheduleSave()
        }
    }

    private func updateScannedFlag(doc: PDFDocument, pageNum: Int) {
        let idx = max(0, pageNum - 1)
        if let cached = scannedCache[idx] {
            currentPageScanned = cached
            return
        }
        guard let pg = doc.page(at: idx) else {
            currentPageScanned = false
            return
        }
        let trimmed = (pg.string ?? "").trimmingCharacters(in: .whitespacesAndNewlines)
        if !trimmed.isEmpty {
            scannedCache[idx] = false
            currentPageScanned = false
            return
        }
        currentPageScanned = false
        scannedCheckTask?.cancel()
        guard let url = fileURL else { return }
        let pwd = unlockedPassword ?? (password.isEmpty ? nil : password)
        scannedCheckTask = Task {
            let scanned = await Task.detached(priority: .utility) {
                MacPDFHelper.isLikelyScannedPage(url: url, pageIndex: idx, password: pwd)
            }.value
            guard !Task.isCancelled else { return }
            scannedCache[idx] = scanned
            if page == pageNum {
                currentPageScanned = scanned
            }
        }
    }

    private func goToPage(_ target: Int, recordBack: Bool) {
        guard let doc = document, pageCount > 0 else { return }
        let clamped = min(max(1, target), pageCount)
        if recordBack && abs(clamped - page) >= 2 {
            backOriginPage = page
        }
        guard let dest = doc.page(at: clamped - 1) else { return }
        viewer.go(to: dest)
        handlePageChanged(clamped)
    }

    private func zoom(by factor: CGFloat) {
        viewer.autoScales = false
        let next = min(5.0, max(0.35, viewer.scaleFactor * factor))
        viewer.scaleFactor = next
    }

    private func scheduleSave() {
        saveTask?.cancel()
        saveTask = Task {
            try? await Task.sleep(for: .milliseconds(700))
            guard !Task.isCancelled else { return }
            reportProgress()
        }
    }

    private func pauseReadingClock() {
        guard !clockPaused else { return }
        reportProgress()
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

    private func reportProgress() {
        guard book.id != 0, pageCount > 0, !locked else { return }
        let now = Date()
        let elapsed = accountableElapsed(now: now)
        startedAt = now
        _ = life.reportBookProgress(PendingBookProgress(
            bookId: book.id,
            cfi: anchor,
            fraction: Double(page) / Double(pageCount),
            chapterTitle: "第 \(page) 页",
            chapterIndex: page - 1,
            pendingSeconds: elapsed,
            prefs: nil,
            updatedAt: now,
            client: "mac"
        ))
    }

    private func flushOnClose() {
        saveTask?.cancel()
        searchTask?.cancel()
        lookupTask?.cancel()
        noticeTask?.cancel()
        scannedCheckTask?.cancel()
        reportProgress()
        let bid = book.id
        if bid > 0 {
            Task { @MainActor in
                await life.waitForBookProgressFlush(bid)
                await life.flushPendingBookProgress(only: bid)
            }
        }
    }

    private func stayHere() {
        remoteCandidate = nil
        guard book.id > 0, pageCount > 0 else { return }
        let now = Date()
        let elapsed = min(600, max(0, now.timeIntervalSince(startedAt)))
        startedAt = now
        let p = PendingBookProgress(
            bookId: book.id,
            cfi: anchor,
            fraction: Double(page) / Double(pageCount),
            chapterTitle: "第 \(page) 页",
            chapterIndex: page - 1,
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

    private func jumpToRemote(_ remote: BookReadingState) {
        remoteCandidate = nil
        life.acceptRemoteBookProgress(bookId: book.id, remoteCfi: remote.cfi)
        let target = MacPDFHelper.pageFromCFI(remote.cfi)
            ?? max(1, Int((remote.fraction * Double(max(1, pageCount))).rounded()))
        goToPage(target, recordBack: false)
    }

    // MARK: - 书签、划线与查词

    private func toggleBookmark() async {
        guard pageCount > 0 else { return }
        do {
            if let existing = currentBookmark {
                try await life.deleteBookBookmark(bookId: book.id, bookmarkId: existing.id)
                bookmarks.removeAll { $0.id == existing.id }
                showNotice("已取消书签")
            } else {
                let mark = try await life.addBookBookmark(
                    bookId: book.id, cfi: anchor,
                    fraction: Double(page) / Double(pageCount),
                    chapter: "第 \(page) 页", excerpt: ""
                )
                bookmarks.insert(mark, at: 0)
                showNotice("已添加第 \(page) 页书签")
            }
        } catch {
            showNotice(error.localizedDescription)
        }
    }

    private func applyCrossDeviceHighlights(doc: PDFDocument) {
        for hl in highlights {
            let p1 = MacPDFHelper.pageFromCFI(hl.cfi) ?? 1
            guard let pg = doc.page(at: min(doc.pageCount, max(1, p1)) - 1),
                  !hl.quote.isEmpty else { continue }
            let tag = "hk-hl-\(hl.id)"
            if pg.annotations.contains(where: { $0.userName == tag }) { continue }
            guard let pageStr = pg.string as NSString? else { continue }
            let range = pageStr.range(of: hl.quote, options: .caseInsensitive)
            if range.location != NSNotFound, let sel = pg.selection(for: range) {
                attachAnnotation(for: sel, on: pg, highlight: hl)
            }
        }
    }

    private func attachAnnotation(for selection: PDFSelection, on pg: PDFPage, highlight: BookHighlight) {
        let tag = "hk-hl-\(highlight.id)"
        let color = MacPDFHelper.annotationColor(for: highlight.color)
        for lineSel in selection.selectionsByLine() {
            let bounds = lineSel.bounds(for: pg)
            guard bounds.width > 1 && bounds.height > 1 else { continue }
            let ann = PDFAnnotation(bounds: bounds, forType: .highlight, withProperties: nil)
            ann.color = color
            ann.userName = tag
            pg.addAnnotation(ann)
        }
    }

    private func createHighlight(color: String, openEditor: Bool) async {
        let quote = selectedText.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !quote.isEmpty else { return }
        let curSel = viewer.currentSelection
        let cfi = "pdf:\(page):\(String(quote.prefix(40)))"
        do {
            let hl = try await life.addBookHighlight(bookId: book.id, cfi: cfi, quote: quote, chapterTitle: "第 \(page) 页", color: color)
            highlights.removeAll { $0.id == hl.id }
            highlights.insert(hl, at: 0)
            if let curSel, let pg = curSel.pages.first {
                attachAnnotation(for: curSel, on: pg, highlight: hl)
            }
            viewer.clearSelection()
            selectedText = ""
            if openEditor { editingHighlight = hl }
        } catch {
            showNotice(error.localizedDescription)
        }
    }

    private func saveHighlight(_ hl: BookHighlight, note: String, color: String) async {
        do {
            let updated = try await life.updateBookHighlight(bookId: book.id, highlightId: hl.id, note: note, color: color)
            if let idx = highlights.firstIndex(where: { $0.id == hl.id }) { highlights[idx] = updated }
            let tag = "hk-hl-\(hl.id)"
            let nsColor = MacPDFHelper.annotationColor(for: updated.color)
            if let doc = document {
                for i in 0..<doc.pageCount {
                    guard let pg = doc.page(at: i) else { continue }
                    for ann in pg.annotations where ann.userName == tag { ann.color = nsColor }
                }
            }
            editingHighlight = nil
        } catch {
            showNotice(error.localizedDescription)
        }
    }

    private func deleteHighlight(_ hl: BookHighlight) async {
        do {
            try await life.deleteBookHighlight(bookId: book.id, highlightId: hl.id)
            highlights.removeAll { $0.id == hl.id }
            let tag = "hk-hl-\(hl.id)"
            if let doc = document {
                for i in 0..<doc.pageCount {
                    guard let pg = doc.page(at: i) else { continue }
                    for ann in pg.annotations where ann.userName == tag { pg.removeAnnotation(ann) }
                }
            }
            editingHighlight = nil
        } catch {
            showNotice(error.localizedDescription)
        }
    }

    private func lookup(surface raw: String) {
        let surface = String(raw.trimmingCharacters(in: .whitespacesAndNewlines).prefix(24))
        guard !surface.isEmpty else { return }
        lookupTask?.cancel()
        lookupSurface = surface
        lookupReason = nil
        let lang = book.language.isEmpty ? "ja" : String(book.language.prefix(2)).lowercased()
        let dict = life.books.dictionary
        if let local = dict.lookup(surface: surface, lang: lang) ?? dict.lookupPrefix(in: surface, lang: lang).entry {
            lookupEntry = local
            lookupSource = dict.isInstalled ? "离线词典" : "基础词表"
            lookupLoading = false
            return
        }
        guard life.client != nil, book.id > 0 else {
            lookupLoading = false
            lookupEntry = nil
            lookupReason = dict.isInstalled ? "当前离线，本机词典未收录「\(surface)」" : "当前离线且未下载离线词典"
            return
        }
        lookupLoading = true
        lookupEntry = nil
        lookupTask = Task {
            let entry = await life.lookupBookWord(bookId: book.id, chapter: max(0, page - 1), surface: surface, lang: lang)
            guard !Task.isCancelled else { return }
            lookupLoading = false
            if let entry {
                lookupEntry = entry
                lookupSource = "云端词典"
            } else {
                lookupReason = "没有查到「\(surface)」的释义"
            }
        }
    }

    private func dismissLookup() {
        lookupTask?.cancel()
        lookupLoading = false
        lookupEntry = nil
        lookupReason = nil
    }

    private func find(backward: Bool) {
        let q = searchQuery.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !q.isEmpty, let document, let url = fileURL else { return }
        searchTask?.cancel()
        let origin = searchMatch?.pages.first
        let start = origin.map { document.index(for: $0) } ?? max(0, page - 1)
        let range = origin.flatMap { searchMatch?.range(at: 0, on: $0) }
        let pwd = unlockedPassword ?? (password.isEmpty ? nil : password)
        searchTask = Task {
            let hit = await Task.detached(priority: .userInitiated) {
                await MacPDFHelper.search(url: url, query: q, startPage: start, previous: range, backward: backward, password: pwd)
            }.value
            guard !Task.isCancelled else { return }
            guard let hit, let p = document.page(at: hit.page), let sel = p.selection(for: hit.range) else {
                showNotice("没有找到「\(q)」")
                return
            }
            searchMatch = sel
            viewer.go(to: sel)
            viewer.setCurrentSelection(sel, animate: true)
            handlePageChanged(hit.page + 1)
        }
    }

    private func clearSearch() {
        searchTask?.cancel()
        searchQuery = ""
        searchMatch = nil
        searchActive = false
        viewer.clearSelection()
    }

    private func runOCR() {
        guard let fileURL else { return }
        showingOCR = true
        ocrLoading = true
        ocrLines = []
        let pageIdx = max(0, page - 1)
        let lang = book.language
        let pwd = unlockedPassword ?? (password.isEmpty ? nil : password)
        Task {
            let lines = await Task.detached(priority: .userInitiated) {
                await MacPDFHelper.recognizeText(url: fileURL, pageIndex: pageIdx, languageHint: lang, password: pwd)
            }.value
            ocrLines = lines
            ocrLoading = false
        }
    }

    @discardableResult
    private func dismissTopOverlay() -> Bool {
        if lookupLoading || lookupEntry != nil || lookupReason != nil {
            dismissLookup()
            return true
        }
        if !selectedText.isEmpty {
            viewer.clearSelection()
            selectedText = ""
            return true
        }
        if searchActive {
            clearSearch()
            return true
        }
        if showingSidePanel {
            showingSidePanel = false
            return true
        }
        if showingSettings {
            showingSettings = false
            return true
        }
        return false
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

private extension View {
    @ViewBuilder
    func colorInvert(enabled: Bool) -> some View {
        if enabled {
            self.colorInvert()
        } else {
            self
        }
    }
}
