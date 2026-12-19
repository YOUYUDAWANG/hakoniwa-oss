import AVFoundation
import PDFKit
import SwiftUI

enum PDFPaperTheme: String, CaseIterable {
    case paper = "原稿"
    case sepia = "暖纸"
    case night = "护眼夜读"

    var surfaceColor: Color {
        switch self {
        case .paper: return Color(red: 0.96, green: 0.95, blue: 0.93)
        case .sepia: return Color(red: 0.94, green: 0.90, blue: 0.80)
        case .night: return Color(red: 0.09, green: 0.085, blue: 0.08)
        }
    }
}

enum BookPDFHelper {
    static func pageFromCFI(_ cfi: String) -> Int? {
        guard cfi.hasPrefix("pdf:") else { return nil }
        let rest = cfi.dropFirst(4)
        let numStr = rest.prefix { $0.isNumber }
        return Int(numStr)
    }

    static func splitSentences(_ raw: String) -> [String] {
        let pattern = #"(?<=[。！？!?])|(?<=\.)\s+|\n+"#
        guard let re = try? NSRegularExpression(pattern: pattern) else {
            let trimmed = raw.trimmingCharacters(in: .whitespacesAndNewlines)
            return trimmed.isEmpty ? [] : [trimmed]
        }
        let ns = raw as NSString
        var out: [String] = []
        var pos = 0
        for m in re.matches(in: raw, range: NSRange(location: 0, length: ns.length)) {
            let end = max(pos, m.range.location)
            let chunk = ns.substring(with: NSRange(location: pos, length: end - pos))
                .replacingOccurrences(of: "\\s+", with: " ", options: .regularExpression)
                .trimmingCharacters(in: .whitespacesAndNewlines)
            if !chunk.isEmpty {
                if let last = out.last, last.count < 4, chunk.count < 18 {
                    out[out.count - 1] = last + chunk
                } else {
                    out.append(chunk)
                }
            }
            pos = NSMaxRange(m.range)
        }
        if pos < ns.length {
            let tail = ns.substring(from: pos)
                .replacingOccurrences(of: "\\s+", with: " ", options: .regularExpression)
                .trimmingCharacters(in: .whitespacesAndNewlines)
            if !tail.isEmpty { out.append(tail) }
        }
        return out
    }

    static func extractPageSentences(url: URL, pageIndex: Int) -> (title: String, sentences: [ReaderTTSSentence], totalChapters: Int)? {
        guard let doc = PDFDocument(url: url), doc.pageCount > 0 else { return nil }
        guard pageIndex >= 0, pageIndex < doc.pageCount, let pg = doc.page(at: pageIndex) else { return nil }
        let parts = splitSentences(pg.string ?? "")
        var offset = 0
        let list: [ReaderTTSSentence] = parts.enumerated().map { idx, part in
            let isDlg = part.hasPrefix("「") || part.hasPrefix("『") || part.hasPrefix("“")
            let s = ReaderTTSSentence(
                id: idx, pIdx: idx, start: offset, end: offset + part.count,
                text: part, spokenText: part, isDialogue: isDlg, visible: true
            )
            offset += part.count
            return s
        }
        return ("第 \(pageIndex + 1) 页", list, doc.pageCount)
    }

    static func annotationColor(for name: String) -> UIColor {
        switch BookHighlight.normalizedColor(name) {
        case "rose": return UIColor.systemPink.withAlphaComponent(0.32)
        case "mint": return UIColor.systemGreen.withAlphaComponent(0.32)
        case "sky": return UIColor.systemBlue.withAlphaComponent(0.32)
        case "violet": return UIColor.systemPurple.withAlphaComponent(0.32)
        default: return UIColor(red: 0.92, green: 0.67, blue: 0.24, alpha: 0.36)
        }
    }

    static func inferLanguage(from text: String, bookLanguage: String = "") -> String {
        if text.range(of: #"[\u3040-\u30ff]"#, options: .regularExpression) != nil { return "ja" }
        if text.range(of: #"[\u4e00-\u9fff]"#, options: .regularExpression) != nil { return "zh" }
        let hint = bookLanguage.lowercased()
        if hint.hasPrefix("ja") || hint.hasPrefix("zh") { return String(hint.prefix(2)) }
        return "en"
    }

    /// 精确识别无文本页是否为真正扫描页：绘制到 48x64 RGB8 上下文采样像素，纯空白扉页返回 false。
    static func isLikelyScannedPage(_ pg: PDFPage) -> Bool {
        let trimmed = (pg.string ?? "").trimmingCharacters(in: .whitespacesAndNewlines)
        guard trimmed.isEmpty else { return false }
        let box = pg.bounds(for: .mediaBox)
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
        pg.draw(with: .mediaBox, to: ctx)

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
}

struct BookPDFReader: View {
    let book: LibraryBook
    @Environment(ShuxiModel.self) private var life
    @Environment(\.dismiss) private var dismiss
    @Environment(\.scenePhase) private var phase
    @Environment(\.accessibilityReduceMotion) private var reduceMotion
    @State private var viewer = PDFView()
    @State private var document: PDFDocument?
    @State private var file: URL?
    @State private var page = 0
    @State private var marks: [BookBookmark] = []
    @State private var highlights: [BookHighlight] = []
    @State private var marking = false
    @State private var failure: String?
    @State private var message: String?
    @State private var password = ""
    @State private var locked = false
    @State private var chrome = true
    @State private var paperTheme: PDFPaperTheme = PDFPaperTheme(rawValue: UserDefaults.standard.string(forKey: "shuxi.pdf.theme") ?? "") ?? .paper
    private enum ActivePDFSheet: Identifiable {
        case voices
        case index
        case editHighlight(BookHighlight)
        case explain(PDFExplainTarget)
        case scannedOCR
        case coReading(ReadingQuestion)

        var id: String {
            switch self {
            case .voices: return "voices"
            case .index: return "index"
            case .editHighlight(let h): return "hl-\(h.id)"
            case .explain(let t): return "explain-\(t.id.uuidString)"
            case .scannedOCR: return "ocr"
            case .coReading(let q): return "chat-\(q.id.uuidString)"
            }
        }
    }

    @State private var activeSheet: ActivePDFSheet?
    @State private var pendingSheet: ActivePDFSheet?
    @State private var query = ""
    @State private var searching = false
    @State private var searchEmptyHint = false
    @FocusState private var searchFocused: Bool
    @State private var result: PDFSelection?
    @State private var selectedText = ""
    @State private var searchTask: Task<Void, Never>?
    @State private var scannedCheckTask: Task<Void, Never>?
    @State private var scannedCache: [Int: Bool] = [:]
    @State private var saveTask: Task<Void, Never>?
    @State private var programmaticPageJump = false
    @State private var programmaticSelection = false
    @State private var nextVolume: LibraryBook?
    @State private var backOriginPage: Int?
    @State private var backTurns = 0
    @State private var started: Date?
    @State private var jump = ""
    @State private var inlineJumpOpen = false
    @FocusState private var jumpFocused: Bool
    @State private var scrubbing = false
    @State private var scrubPage: Double = 0
    @State private var scrubOriginPage: Int?
    @State private var horizontal = UserDefaults.standard.bool(forKey: "shuxi.pdf.horizontal")
    @State private var rtl = UserDefaults.standard.bool(forKey: "shuxi.pdf.rtl")
    @State private var currentPageScanned = false

    private func presentSheet(_ next: ActivePDFSheet) {
        if activeSheet != nil {
            pendingSheet = next
            activeSheet = nil
        } else {
            activeSheet = next
        }
    }

    private var tts: BookTTSPlayer { life.books.ttsPlayer }
    private var isListeningThisPDF: Bool { tts.isPlayingBook(book.id) }
    private var isTranscriptMode: Bool { life.books.readerDisplayMode == .dramaTranscript && isListeningThisPDF }
    private var count: Int { document?.pageCount ?? 0 }
    private var anchor: String { "pdf:\(page)" }
    private var marked: BookBookmark? { marks.first { $0.cfi == anchor } }
    private var pdfIsDark: Bool { paperTheme == .night }
    private var pdfInk: Color { pdfIsDark ? Color(white: 0.94) : Color(red: 28 / 255, green: 27 / 255, blue: 25 / 255) }
    private var pdfHairline: Color { pdfIsDark ? Color.white.opacity(0.14) : Color.black.opacity(0.10) }

    var body: some View {
        NavigationStack {
            ZStack {
                paperTheme.surfaceColor.ignoresSafeArea()
                if isTranscriptMode {
                    ShuxiDramaStageView(
                        collapseIcon: "chevron.backward",
                        collapseLabel: "回书架",
                        onCollapse: { dismiss() },
                        onSwitchToOriginal: {
                            withAnimation(.easeOut(duration: 0.16)) {
                                life.books.readerDisplayMode = .originalText
                            }
                            tts.userTurnedAway = false
                            syncPDFToActiveTTS(selectSentence: true)
                        },
                        onAsk: { sent in
                            askNijika(quote: sent.text, pageNum: tts.activeChapterIndex + 1)
                        }
                    )
                    .environment(life)
                    .transition(.opacity)
                } else if let document, !locked {
                    pdfStage(document: document)
                        .overlay(alignment: .top) {
                            if chrome {
                                pdfTopBar
                                    .transition(.move(edge: .top).combined(with: .opacity))
                            }
                        }
                        .overlay(alignment: .bottom) {
                            if chrome || searching || isListeningThisPDF {
                                controls
                                    .transition(.move(edge: .bottom).combined(with: .opacity))
                            }
                        }
                } else if let failure {
                    ContentUnavailableView {
                        Label("无法打开 PDF", systemImage: "doc.badge.ellipsis")
                    } description: { Text(failure) } actions: {
                        Button("重试") { Task { await load() } }
                    }
                    .overlay(alignment: .topLeading) {
                        pdfBackCircleButton
                            .padding(.leading, 14)
                            .padding(.top, 6)
                    }
                } else if !locked {
                    Group {
                        if let prog = life.books.downloadProgress[book.id], prog > 0.01 {
                            ProgressView("正在下载 PDF \(Int((prog * 100).rounded()))%", value: prog)
                                .tint(ShuxiTheme.accent)
                                .padding(.horizontal, 48)
                        } else {
                            ProgressView("正在打开 PDF…")
                        }
                    }
                    .frame(maxWidth: .infinity, maxHeight: .infinity)
                    .overlay(alignment: .topLeading) {
                        pdfBackCircleButton
                            .padding(.leading, 14)
                            .padding(.top, 6)
                    }
                }
            }
            .toolbar(.hidden, for: .navigationBar)
            .statusBarHidden(document != nil && !locked && !chrome && !isTranscriptMode)
            .sheet(item: $activeSheet, onDismiss: {
                if let next = pendingSheet {
                    pendingSheet = nil
                    activeSheet = next
                }
            }) { which in
                switch which {
                case .voices:
                    ReaderTTSVoicesSheet(player: tts, theme: paperTheme == .night ? .night : .paper)
                        .environment(life)
                        .presentationDetents([.large])
                        .presentationDragIndicator(.visible)
                case .index:
                    if let document {
                        PDFIndex(
                            document: document, marks: marks, highlights: highlights, current: page,
                            go: { go($0, recordBack: true) },
                            editHighlight: { hl in presentSheet(.editHighlight(hl)) }
                        )
                    }
                case .editHighlight(let hl):
                    PDFHighlightNoteSheet(
                        highlight: hl,
                        onSave: { note, color in await saveHighlightNote(hl, note: note, color: color) },
                        onDelete: { await deleteHighlight(hl) }
                    )
                case .explain(let target):
                    PDFExplainSheet(book: book, target: target) { quote, pgNum in
                        askNijika(quote: quote, pageNum: pgNum)
                    }
                case .scannedOCR:
                    if let pg = document?.page(at: max(0, page - 1)) {
                        ScannedPageOCRInspectorSheet(
                            book: book,
                            pdfPage: pg,
                            pageNumber: max(1, page),
                            onSpeakLines: { lines in startOCRPageTTS(lines: lines, pageIndex: max(0, page - 1)) },
                            onAskNijika: { quote in askNijika(quote: quote, pageNum: max(1, page)) }
                        )
                        .environment(life)
                    }
                case .coReading(let shown):
                    ReaderCoReadingSheet(
                        bookId: shown.book.id,
                        bookTitle: shown.book.displayTitle, chapter: shown.chapter,
                        quote: shown.quote, initialPrefill: shown.prefill, spoilerMode: "protect",
                        onClose: {
                            life.books.visibleChatBookID = nil
                        }
                    )
                    .onAppear { life.books.visibleChatBookID = shown.book.id }
                    .presentationDetents([.medium, .large])
                    .presentationDragIndicator(.visible)
                }
            }
            .alert("需要 PDF 密码", isPresented: $locked) {
                SecureField("密码", text: $password)
                Button("打开") {
                    defer { password = "" }
                    if document?.unlock(withPassword: password) == true { ready() }
                    else { document = nil; failure = "密码不正确" }
                }
                Button("取消", role: .cancel) { dismiss() }
            }
            .alert("阅读", isPresented: Binding(get: { message != nil }, set: { if !$0 { message = nil } })) {
                Button("好") {}
            } message: { Text(message ?? "") }
        }
        .preferredColorScheme((isTranscriptMode || paperTheme == .night) ? .dark : .light)
        .task { await load() }
        .onChange(of: phase) { _, next in
            if next == .active { started = Date() } else { save(); started = nil }
        }
        .onChange(of: tts.activeChapterIndex) { _, _ in
            if isListeningThisPDF && !tts.userTurnedAway && !isTranscriptMode {
                syncPDFToActiveTTS(selectSentence: true)
            }
        }
        .onChange(of: tts.currentIndex) { _, _ in
            if isListeningThisPDF && !tts.userTurnedAway && !isTranscriptMode {
                syncPDFToActiveTTS(selectSentence: true)
            }
        }
        .onDisappear {
            life.books.readerDisplayMode = .originalText
            searchTask?.cancel()
            scannedCheckTask?.cancel()
            saveTask?.cancel()
            save()
            started = nil
        }
        .onChange(of: paperTheme) { _, next in
            UserDefaults.standard.set(next.rawValue, forKey: "shuxi.pdf.theme")
        }
        .onChange(of: horizontal) { _, next in
            UserDefaults.standard.set(next, forKey: "shuxi.pdf.horizontal")
        }
        .onChange(of: rtl) { _, next in
            UserDefaults.standard.set(next, forKey: "shuxi.pdf.rtl")
        }
        .onChange(of: searching) { _, active in
            if active { searchFocused = true } else { searchEmptyHint = false }
        }
    }

    @ViewBuilder
    private func pdfStage(document: PDFDocument) -> some View {
        PDFCanvas(
            viewer: viewer,
            document: document,
            initial: page,
            horizontal: horizontal,
            rtl: rtl,
            onSingleTap: {
                if selectedText.isEmpty && !searching {
                    withAnimation(.easeOut(duration: 0.16)) { chrome.toggle() }
                }
            }
        )
        .ignoresSafeArea()
        .colorInvert(active: paperTheme == .night)
        .hueRotation(paperTheme == .night ? .degrees(180) : .zero)
        .overlay {
            if paperTheme == .sepia {
                Color(red: 0.93, green: 0.87, blue: 0.72).opacity(0.28).blendMode(.multiply).ignoresSafeArea().allowsHitTesting(false)
            }
        }
        .onReceive(NotificationCenter.default.publisher(for: .PDFViewPageChanged, object: viewer)) { _ in
            guard let current = viewer.currentPage else { return }
            let index = document.index(for: current)
            scheduleScannedCheck(pageIndex: index, pageObj: current)
            let nextPage = index + 1
            guard index < count, page != nextPage else {
                programmaticPageJump = false
                return
            }
            if programmaticPageJump {
                programmaticPageJump = false
            } else if isListeningThisPDF {
                tts.userTurnedAway = true
            } else if page > 0 && abs(nextPage - page) >= 2 && backOriginPage != page {
                backOriginPage = page
                backTurns = 0
            } else if backOriginPage != nil {
                backTurns += 1
                if backTurns >= 4 { backOriginPage = nil }
            }
            page = nextPage
            scheduleSave()
        }
        .onReceive(NotificationCenter.default.publisher(for: .PDFViewSelectionChanged, object: viewer)) { _ in
            if programmaticSelection {
                programmaticSelection = false
                return
            }
            let raw = viewer.currentSelection?.string?.trimmingCharacters(in: .whitespacesAndNewlines) ?? ""
            selectedText = raw
        }
        .overlay(alignment: .top) {
            if currentPageScanned && count > 0 {
                Button {
                    HibiHaptics.light()
                    presentSheet(.scannedOCR)
                } label: {
                    Label("扫描页 · 点此识字查词与朗读", systemImage: "text.viewfinder")
                        .font(.caption.weight(.medium))
                        .foregroundStyle(pdfInk)
                        .padding(.horizontal, 12).padding(.vertical, 6)
                        .shuxiGlassCapsule(hairline: pdfHairline, isDark: pdfIsDark)
                }
                .buttonStyle(.plain)
                .padding(.top, chrome ? 60 : 12)
            }
        }
        .overlay(alignment: .bottom) {
            let bottomPad: CGFloat = (chrome && isListeningThisPDF) ? 132 : ((chrome || isListeningThisPDF) ? 74 : 18)
            if !selectedText.isEmpty && !searching {
                selectionCapsule.padding(.bottom, bottomPad)
            } else if let origin = backOriginPage, !searching {
                Button {
                    HibiHaptics.selection()
                    backOriginPage = nil
                    go(origin, recordBack: false)
                } label: {
                    Label("回到第 \(origin) 页", systemImage: "arrow.uturn.backward")
                        .font(.caption.weight(.medium))
                        .foregroundStyle(pdfInk)
                        .padding(.horizontal, 14).frame(height: 36)
                        .shuxiGlassCapsule(hairline: pdfHairline, isDark: pdfIsDark)
                }
                .buttonStyle(.plain)
                .padding(.bottom, bottomPad)
            } else if count > 0 && page >= count && !searching, let next = nextVolume {
                Button {
                    save()
                    life.openNextVolume(next)
                } label: {
                    let lbl = next.series?.displayLabel ?? next.displayTitle
                    Label("下一卷 · \(lbl)", systemImage: "arrow.right.circle.fill")
                        .font(.caption.weight(.semibold))
                        .foregroundStyle(ShuxiTheme.accent)
                        .padding(.horizontal, 16).frame(height: 38)
                        .shuxiGlassCapsule(hairline: pdfHairline, isDark: pdfIsDark)
                }
                .buttonStyle(.plain)
                .padding(.bottom, bottomPad)
            }
        }
    }

    private func scheduleScannedCheck(pageIndex: Int, pageObj: PDFPage) {
        if let cached = scannedCache[pageIndex] {
            currentPageScanned = cached
            return
        }
        if !(pageObj.string ?? "").trimmingCharacters(in: .whitespacesAndNewlines).isEmpty {
            scannedCache[pageIndex] = false
            currentPageScanned = false
            return
        }
        scannedCheckTask?.cancel()
        scannedCheckTask = Task {
            let result = await Task.detached(priority: .utility) {
                BookPDFHelper.isLikelyScannedPage(pageObj)
            }.value
            guard !Task.isCancelled else { return }
            scannedCache[pageIndex] = result
            if self.page - 1 == pageIndex {
                self.currentPageScanned = result
            }
        }
    }

    private var pdfBackCircleButton: some View {
        Button {
            HibiHaptics.light()
            dismiss()
        } label: {
            Image(systemName: "chevron.backward")
                .font(.system(size: 16, weight: .semibold))
                .foregroundStyle(pdfInk)
                .frame(width: 42, height: 42)
                .shuxiGlassCircle(hairline: pdfHairline, isDark: pdfIsDark)
        }
        .buttonStyle(.plain)
        .accessibilityLabel("返回书架")
    }

    private var pdfTopBar: some View {
        HStack(spacing: 10) {
            Button {
                HibiHaptics.light()
                dismiss()
            } label: {
                HStack(spacing: 6) {
                    Image(systemName: "chevron.backward")
                        .font(.system(size: 15, weight: .semibold))
                    VStack(alignment: .leading, spacing: 0.5) {
                        Text(book.displayTitle)
                            .font(.system(size: 13.5, weight: .semibold))
                            .kerning(-0.2)
                            .lineLimit(1)
                        if count > 0 {
                            Text("第 \(page) / \(count) 页")
                                .font(.system(size: 10.5).monospacedDigit())
                                .opacity(0.62)
                                .lineLimit(1)
                        }
                    }
                }
                .foregroundStyle(pdfInk)
                .padding(.leading, 12)
                .padding(.trailing, 14)
                .frame(height: 44)
                .shuxiGlassCapsule(hairline: pdfHairline, isDark: pdfIsDark)
            }
            .buttonStyle(.plain)
            .accessibilityLabel("返回书架")

            Spacer(minLength: 4)

            if count > 0 && !locked {
                HStack(spacing: 0) {
                    Button {
                        HibiHaptics.light()
                        presentSheet(.index)
                    } label: {
                        Image(systemName: "list.bullet")
                            .font(.system(size: 15.5, weight: .medium))
                            .foregroundStyle(pdfInk)
                            .frame(width: 38, height: 44)
                            .contentShape(Rectangle())
                    }
                    .buttonStyle(.plain)
                    .accessibilityLabel("目录与笔记")

                    Button {
                        HibiHaptics.light()
                        if isListeningThisPDF {
                            withAnimation(.easeOut(duration: 0.16)) { life.books.readerDisplayMode = .dramaTranscript }
                        } else {
                            startGlobalTTS(fromQuote: "")
                        }
                    } label: {
                        Image(systemName: isListeningThisPDF ? "waveform" : "headphones")
                            .font(.system(size: 15.5, weight: .medium))
                            .foregroundStyle(isListeningThisPDF ? ShuxiTheme.accent : pdfInk)
                            .symbolEffect(.variableColor.iterative, isActive: isListeningThisPDF && tts.isPlaying && !reduceMotion)
                            .frame(width: 38, height: 44)
                            .contentShape(Rectangle())
                    }
                    .buttonStyle(.plain)
                    .accessibilityLabel(isListeningThisPDF ? "展开台本" : "朗读本页")

                    Button {
                        Task { await toggleMark() }
                    } label: {
                        Image(systemName: marked == nil ? "bookmark" : "bookmark.fill")
                            .font(.system(size: 15.5, weight: .medium))
                            .foregroundStyle(marked == nil ? pdfInk : ShuxiTheme.accent)
                            .frame(width: 38, height: 44)
                            .contentShape(Rectangle())
                    }
                    .buttonStyle(.plain)
                    .disabled(marking)
                    .accessibilityLabel(marked == nil ? "添加书签" : "移除书签")

                    Menu {
                        Menu {
                            ForEach(PDFPaperTheme.allCases, id: \.self) { t in
                                Button { paperTheme = t } label: {
                                    if paperTheme == t { Label(t.rawValue, systemImage: "checkmark") } else { Text(t.rawValue) }
                                }
                            }
                        } label: { Label("纸色：\(paperTheme.rawValue)", systemImage: "circle.lefthalf.filled") }
                        Button("搜索", systemImage: "magnifyingglass") {
                            inlineJumpOpen = false
                            searching = true
                        }
                        Button("页内识字查词", systemImage: "text.viewfinder") {
                            HibiHaptics.light()
                            presentSheet(.scannedOCR)
                        }
                        Divider()
                        Button(horizontal ? "连续滚动" : "横向翻页", systemImage: "book.pages") {
                            let current = viewer.currentPage
                            horizontal.toggle()
                            viewer.displayMode = horizontal ? .singlePage : .singlePageContinuous
                            viewer.displayDirection = horizontal ? .horizontal : .vertical
                            viewer.usePageViewController(horizontal)
                            viewer.autoScales = true
                            if let current { viewer.go(to: current) }
                        }
                        if horizontal {
                            Button(rtl ? "改为左开（从左往右）" : "改为右开（日文竖排）", systemImage: "arrow.left.arrow.right") {
                                rtl.toggle()
                                viewer.displaysRTL = rtl
                            }
                        }
                        Button("适合页面", systemImage: "arrow.down.right.and.arrow.up.left") { viewer.autoScales = true }
                        if let file { ShareLink(item: file) { Label("分享原文件", systemImage: "square.and.arrow.up") } }
                    } label: {
                        Image(systemName: "ellipsis")
                            .font(.system(size: 15.5, weight: .medium))
                            .foregroundStyle(pdfInk)
                            .frame(width: 38, height: 44)
                            .contentShape(Rectangle())
                    }
                    .accessibilityLabel("更多")
                }
                .padding(.horizontal, 4)
                .shuxiGlassCapsule(hairline: pdfHairline, isDark: pdfIsDark)
            }
        }
        .padding(.horizontal, 14)
        .padding(.top, 6)
    }

    private var selectionCapsule: some View {
        VStack(spacing: 0) {
            HStack(spacing: 12) {
                ForEach(BookHighlight.colors, id: \.self) { colorName in
                    Button {
                        HibiHaptics.selection()
                        Task { await createHighlight(color: colorName, openEditor: false) }
                    } label: {
                        Circle()
                            .fill(BookHighlightPalette.color(colorName))
                            .frame(width: 20, height: 20)
                            .overlay(Circle().strokeBorder(pdfHairline, lineWidth: 0.6))
                    }
                    .buttonStyle(.plain)
                    .accessibilityLabel("划线 \(colorName)")
                }
                Spacer(minLength: 8)
                Button {
                    viewer.clearSelection()
                    selectedText = ""
                } label: {
                    Image(systemName: "xmark")
                        .font(.system(size: 12, weight: .semibold))
                        .foregroundStyle(pdfInk.opacity(0.6))
                        .frame(width: 26, height: 26)
                        .contentShape(Rectangle())
                }
                .buttonStyle(.plain)
                .accessibilityLabel("取消选择")
            }
            .padding(.horizontal, 16)
            .padding(.vertical, 10)

            Rectangle().fill(pdfHairline).frame(height: 0.5)

            HStack(spacing: 4) {
                pdfSelectionAction(selectedText.count <= 24 ? "查词" : "精解") {
                    let quote = selectedText
                    let pgNum = max(1, page)
                    let pageStr = (document?.page(at: pgNum - 1)?.string ?? "").trimmingCharacters(in: .whitespacesAndNewlines)
                    let lang = BookPDFHelper.inferLanguage(from: quote + " " + pageStr, bookLanguage: book.language)
                    viewer.clearSelection()
                    selectedText = ""
                    presentSheet(.explain(PDFExplainTarget(quote: quote, page: pgNum, paragraph: String(pageStr.prefix(1400)), lang: lang)))
                }
                pdfSelectionAction("想法") { Task { await createHighlight(color: "amber", openEditor: true) } }
                pdfSelectionAction("从这读") { startGlobalTTS(fromQuote: selectedText) }
                if life.owner {
                    pdfSelectionAction("问小夏") { askNijika(quote: selectedText, pageNum: page) }
                }
                pdfSelectionAction("复制") {
                    UIPasteboard.general.string = selectedText
                    viewer.clearSelection()
                    selectedText = ""
                }
            }
            .padding(.horizontal, 8)
            .padding(.vertical, 6)
        }
        .frame(maxWidth: min(360, UIScreen.main.bounds.width - 28))
        .background(.ultraThinMaterial, in: RoundedRectangle(cornerRadius: 18, style: .continuous))
        .overlay(RoundedRectangle(cornerRadius: 18, style: .continuous).strokeBorder(pdfHairline, lineWidth: 0.5))
        .shadow(color: .black.opacity(pdfIsDark ? 0.42 : 0.16), radius: 18, y: 6)
    }

    private func pdfSelectionAction(_ title: String, action: @escaping () -> Void) -> some View {
        Button(action: action) {
            Text(title)
                .font(.system(size: 13.5, weight: .medium))
                .foregroundStyle(pdfInk)
                .padding(.horizontal, 9)
                .frame(height: 34)
                .contentShape(Rectangle())
        }
        .buttonStyle(.plain)
    }

    @ViewBuilder private var controls: some View {
        if searching {
            VStack(spacing: 6) {
                if searchEmptyHint {
                    Text("没有找到匹配的文字")
                        .font(.caption.weight(.medium))
                        .foregroundStyle(ShuxiTheme.accent)
                        .padding(.horizontal, 12)
                        .padding(.vertical, 5)
                        .shuxiGlassCapsule(hairline: pdfHairline, isDark: pdfIsDark)
                }
                HStack(spacing: 10) {
                    TextField("搜索 PDF", text: $query)
                        .focused($searchFocused)
                        .submitLabel(.search)
                        .onSubmit { find(backward: false) }
                        .onChange(of: query) { result = nil; searchEmptyHint = false; searchTask?.cancel() }
                    Button("上一个", systemImage: "chevron.up") { find(backward: true) }
                        .labelStyle(.iconOnly)
                        .frame(width: 34, height: 34)
                    Button("下一个", systemImage: "chevron.down") { find(backward: false) }
                        .labelStyle(.iconOnly)
                        .frame(width: 34, height: 34)
                    Button("完成") { searching = false; searchEmptyHint = false; searchTask?.cancel(); viewer.clearSelection() }
                        .font(.subheadline.weight(.medium))
                }
                .foregroundStyle(pdfInk)
                .padding(.horizontal, 16)
                .padding(.vertical, 10)
                .shuxiGlassCapsule(hairline: pdfHairline, isDark: pdfIsDark)
                .padding(.horizontal, 14)
                .padding(.bottom, 8)
            }
        } else {
            VStack(spacing: 8) {
                if isListeningThisPDF {
                    pdfFloatingAudioCapsule
                }
                if chrome && count > 0 {
                    pdfBottomBar
                        .padding(.horizontal, 14)
                        .padding(.bottom, 8)
                }
            }
        }
    }

    private var pdfBottomBar: some View {
        Group {
            if inlineJumpOpen {
                HStack(spacing: 10) {
                    Text("跳至")
                        .font(.system(size: 13, weight: .medium))
                        .foregroundStyle(pdfInk.opacity(0.65))
                    TextField("1–\(count)", text: $jump)
                        .keyboardType(.numberPad)
                        .focused($jumpFocused)
                        .font(.system(size: 14, weight: .semibold).monospacedDigit())
                        .foregroundStyle(pdfInk)
                        .frame(maxWidth: 90)
                        .submitLabel(.go)
                        .onSubmit { commitInlineJump() }
                    Text("/ \(count) 页")
                        .font(.system(size: 12.5).monospacedDigit())
                        .foregroundStyle(pdfInk.opacity(0.55))
                    Spacer(minLength: 4)
                    Button("前往") { commitInlineJump() }
                        .font(.system(size: 13.5, weight: .semibold))
                        .foregroundStyle(ShuxiTheme.accent)
                    Button("取消") {
                        inlineJumpOpen = false
                        jumpFocused = false
                    }
                    .font(.system(size: 13.5))
                    .foregroundStyle(pdfInk.opacity(0.65))
                }
                .padding(.horizontal, 16)
                .frame(height: 48)
                .shuxiGlassCapsule(hairline: pdfHairline, isDark: pdfIsDark, interactive: false)
            } else {
                let displayPage = scrubbing ? min(count, max(1, Int(scrubPage.rounded()) + 1)) : page
                let pct = count > 0 ? Int((Double(displayPage) / Double(count) * 100).rounded()) : 0
                HStack(spacing: 12) {
                    Button {
                        HibiHaptics.light()
                        jump = "\(page)"
                        withAnimation(.easeOut(duration: 0.16)) { inlineJumpOpen = true }
                        DispatchQueue.main.asyncAfter(deadline: .now() + 0.05) { jumpFocused = true }
                    } label: {
                        Text("\(displayPage) / \(count)")
                            .font(.system(size: 12.5, weight: .semibold).monospacedDigit())
                            .foregroundStyle(pdfInk)
                            .frame(minWidth: 54, alignment: .leading)
                    }
                    .buttonStyle(.plain)
                    .accessibilityLabel("第 \(displayPage) 页，共 \(count) 页，轻点输入页码")

                    DramaCapsuleScrubber(
                        value: Binding(
                            get: { scrubbing ? scrubPage : Double(max(0, page - 1)) },
                            set: { scrubPage = $0 }
                        ),
                        maxValue: Double(max(1, count - 1)),
                        isRTL: horizontal && rtl,
                        trackColor: pdfInk.opacity(0.16),
                        fillColor: ShuxiTheme.accent,
                        thumbColor: pdfIsDark ? Color(white: 0.94) : .white,
                        disabled: count <= 1,
                        onEditingChanged: { editing in
                            if editing {
                                scrubOriginPage = page
                                scrubPage = Double(max(0, page - 1))
                                scrubbing = true
                            } else if scrubbing {
                                scrubbing = false
                                let target = min(count, max(1, Int(scrubPage.rounded()) + 1))
                                if let origin = scrubOriginPage, abs(target - origin) >= 2 {
                                    backOriginPage = origin
                                    backTurns = 0
                                }
                                scrubOriginPage = nil
                                go(target, recordBack: false)
                            }
                        }
                    )

                    Text("\(pct)%")
                        .font(.system(size: 12).monospacedDigit())
                        .foregroundStyle(pdfInk.opacity(0.58))
                        .frame(minWidth: 32, alignment: .trailing)
                }
                .padding(.horizontal, 16)
                .frame(height: 48)
                .shuxiGlassCapsule(hairline: pdfHairline, isDark: pdfIsDark, interactive: false)
            }
        }
    }

    private func commitInlineJump() {
        let trimmed = jump.trimmingCharacters(in: .whitespacesAndNewlines)
        if let n = Int(trimmed) {
            go(n, recordBack: true)
        }
        inlineJumpOpen = false
        jumpFocused = false
    }

    private var pdfFloatingAudioCapsule: some View {
        let fg: Color = paperTheme == .night ? .white : Color(red: 28 / 255, green: 27 / 255, blue: 25 / 255)
        let bgInk: Color = paperTheme == .night ? ShuxiDramaPalette.inkOnLight : .white
        return ReaderAudioBar(
            player: tts, ink: fg, paper: bgInk,
            fromPage: { startGlobalTTS(fromQuote: "") },
            returnToSpeech: {
                tts.userTurnedAway = false
                syncPDFToActiveTTS(selectSentence: true)
            },
            showTranscript: {
                withAnimation(reduceMotion ? nil : .easeOut(duration: 0.16)) {
                    life.books.readerDisplayMode = .dramaTranscript
                }
            },
            voices: { presentSheet(.voices) }
        ).padding(.horizontal, 14)
    }

    private func load() async {
        failure = nil
        do {
            async let remote = life.remoteBookReading(book)
            let url = try await life.ensureBookLocal(book)
            let env = await remote ?? life.localBookReading(book)
            try Task.checkCancellation()
            guard let pdf = PDFDocument(url: url) else { throw CocoaError(.fileReadCorruptFile) }
            file = url
            marks = env.bookmarks
            highlights = env.highlights
            nextVolume = life.nextSeriesVolume(after: book, remoteHint: env.nextVolume)
            let jumpCFI = life.consumePendingJump(for: book.id)
            page = jumpCFI.flatMap(BookPDFHelper.pageFromCFI) ?? BookPDFHelper.pageFromCFI(env.state.cfi) ?? 1
            document = pdf
            if pdf.isLocked { locked = true } else { ready() }
        } catch is CancellationError {} catch { failure = error.localizedDescription }
    }

    private func ready() {
        guard count > 0 else { document = nil; failure = "文件没有可阅读的页面"; return }
        page = min(count, max(1, page))
        started = Date()
        if let pg = document?.page(at: page - 1) {
            scheduleScannedCheck(pageIndex: page - 1, pageObj: pg)
        }
        applyCrossDeviceHighlights()
        scheduleSave()
    }

    private func go(_ number: Int, recordBack: Bool = true) {
        let clamped = min(count, max(1, number))
        if recordBack && page > 0 && abs(clamped - page) >= 2 {
            backOriginPage = page
            backTurns = 0
        }
        guard let dest = document?.page(at: clamped - 1) else { return }
        viewer.go(to: dest)
    }

    private func scheduleSave() {
        saveTask?.cancel()
        saveTask = Task {
            do { try await Task.sleep(for: .milliseconds(750)); save() } catch {}
        }
    }

    private func save() {
        guard let started, count > 0, page > 0, !locked else { return }
        let now = Date()
        self.started = now
        _ = life.reportBookProgress(PendingBookProgress(
            bookId: book.id,
            cfi: anchor,
            fraction: Double(page) / Double(count),
            chapterTitle: "第 \(page) 页",
            chapterIndex: page - 1,
            pendingSeconds: min(300, now.timeIntervalSince(started)),
            prefs: nil,
            updatedAt: now
        ))
    }

    private func toggleMark() async {
        marking = true
        defer { marking = false }
        do {
            if let marked {
                try await life.deleteBookBookmark(bookId: book.id, bookmarkId: marked.id)
                marks.removeAll { $0.id == marked.id }
            } else {
                let mark = try await life.addBookBookmark(bookId: book.id, cfi: anchor, fraction: Double(page) / Double(count), chapter: "第 \(page) 页", excerpt: "")
                marks.append(mark)
            }
        } catch { message = error.localizedDescription }
    }

    private func applyCrossDeviceHighlights() {
        guard let document else { return }
        for hl in highlights {
            let p1 = BookPDFHelper.pageFromCFI(hl.cfi) ?? 1
            guard let pg = document.page(at: min(count, max(1, p1)) - 1),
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
        let color = BookPDFHelper.annotationColor(for: highlight.color)
        for lineSel in selection.selectionsByLine() {
            let bounds = lineSel.bounds(for: pg)
            guard bounds.width > 1 && bounds.height > 1 else { continue }
            let ann = PDFAnnotation(bounds: bounds, forType: .highlight, withProperties: nil)
            ann.color = color
            ann.userName = tag
            pg.addAnnotation(ann)
        }
    }

    private func createHighlight(color: String = "amber", openEditor: Bool) async {
        let quote = selectedText.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !quote.isEmpty else { return }
        let curSel = viewer.currentSelection
        let p = page > 0 ? page : 1
        let cfi = "pdf:\(p):\(String(quote.prefix(40)))"
        do {
            let hl = try await life.addBookHighlight(bookId: book.id, cfi: cfi, quote: quote, chapterTitle: "第 \(p) 页", color: color)
            highlights.insert(hl, at: 0)
            if let curSel, let pg = curSel.pages.first { attachAnnotation(for: curSel, on: pg, highlight: hl) }
            viewer.clearSelection()
            selectedText = ""
            if openEditor { presentSheet(.editHighlight(hl)) }
        } catch { message = error.localizedDescription }
    }

    private func saveHighlightNote(_ hl: BookHighlight, note: String, color: String) async {
        do {
            let updated = try await life.updateBookHighlight(bookId: book.id, highlightId: hl.id, note: note, color: color)
            if let idx = highlights.firstIndex(where: { $0.id == hl.id }) { highlights[idx] = updated }
            let tag = "hk-hl-\(hl.id)"
            let uiColor = BookPDFHelper.annotationColor(for: updated.color)
            if let document {
                for i in 0..<document.pageCount {
                    guard let pg = document.page(at: i) else { continue }
                    for ann in pg.annotations where ann.userName == tag { ann.color = uiColor }
                }
            }
        } catch { message = error.localizedDescription }
    }

    private func deleteHighlight(_ hl: BookHighlight) async {
        do {
            try await life.deleteBookHighlight(bookId: book.id, highlightId: hl.id)
            highlights.removeAll { $0.id == hl.id }
            let tag = "hk-hl-\(hl.id)"
            if let document {
                for i in 0..<document.pageCount {
                    guard let pg = document.page(at: i) else { continue }
                    for ann in pg.annotations where ann.userName == tag { pg.removeAnnotation(ann) }
                }
            }
        } catch { message = error.localizedDescription }
    }

    private func askNijika(quote: String, pageNum: Int) {
        guard life.owner, life.books.activeReader?.id == book.id else { return }
        let p = max(1, pageNum)
        let fallback = (document?.page(at: p - 1)?.string ?? "").trimmingCharacters(in: .whitespacesAndNewlines)
        let excerpt = quote.isEmpty ? String(fallback.prefix(400)) : quote
        let ch = "第 \(p) 页"
        let prefill = excerpt.isEmpty
            ? "我在读《\(book.displayTitle)》「\(ch)」，想和你聊聊"
            : "我在读《\(book.displayTitle)》「\(ch)」，读到这一段想和你聊聊：\n「\(excerpt)」"
        viewer.clearSelection()
        selectedText = ""
        presentSheet(.coReading(ReadingQuestion(book: book, quote: excerpt, chapter: ch, prefill: prefill)))
    }

    private func startGlobalTTS(fromQuote: String) {
        let targetPageIndex = max(0, page - 1)
        let startIdx: Int
        if !fromQuote.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty,
           let url = file,
           let parsed = BookPDFHelper.extractPageSentences(url: url, pageIndex: targetPageIndex) {
            let needle = String(fromQuote.trimmingCharacters(in: .whitespacesAndNewlines).prefix(14))
            startIdx = parsed.sentences.firstIndex { $0.text.contains(needle) } ?? 0
        } else {
            startIdx = 0
        }
        viewer.clearSelection()
        selectedText = ""
        Task {
            let ok = await life.startHeadlessListening(
                book: book,
                chapterIndex: targetPageIndex,
                startSentence: startIdx,
                presentDramaStage: false
            )
            if ok {
                tts.userTurnedAway = false
                syncPDFToActiveTTS(selectSentence: true)
            } else {
                message = "这一页像是扫描版，请点顶部「识字查词」"
            }
        }
    }

    private func startOCRPageTTS(lines: [String], pageIndex: Int) {
        let sentences = lines.enumerated().map { idx, line in
            BookTTSServerSentence(id: idx, pIdx: idx, start: 0, end: line.count, text: line, spokenText: line, isDialogue: false, visible: true)
        }
        guard !sentences.isEmpty else { return }
        let env = BookTTSChapterEnvelope(
            bookId: book.id,
            chapterIndex: pageIndex,
            chapterTitle: "第 \(pageIndex + 1) 页 (OCR)",
            language: book.language.isEmpty ? "ja" : book.language,
            totalChapters: max(1, count),
            hasNext: pageIndex + 1 < count,
            sentences: sentences
        )
        Task {
            let ok = await life.startHeadlessListening(
                book: book,
                chapterIndex: pageIndex,
                startSentence: 0,
                preloadedChapter: env,
                presentDramaStage: true
            )
            if ok { tts.userTurnedAway = false }
        }
    }

    private func syncPDFToActiveTTS(selectSentence: Bool) {
        let targetPage = tts.activeChapterIndex + 1
        if targetPage >= 1 && targetPage <= count && targetPage != page {
            programmaticPageJump = true
            go(targetPage, recordBack: false)
        }
        guard selectSentence,
              let sent = tts.currentSentence,
              let pg = document?.page(at: max(0, min(count - 1, tts.activeChapterIndex))),
              let pStr = pg.string as NSString? else { return }
        let r = pStr.range(of: String(sent.text.prefix(24)))
        if r.location != NSNotFound, let sel = pg.selection(for: r) {
            programmaticSelection = true
            viewer.setCurrentSelection(sel, animate: true)
        }
    }

    private func find(backward: Bool) {
        guard !query.isEmpty, let document else { return }
        searchTask?.cancel()
        searchEmptyHint = false
        let origin = result?.pages.first
        let start = origin.map { document.index(for: $0) } ?? page - 1
        let range = origin.flatMap { result?.range(at: 0, on: $0) }
        let term = query
        searchTask = Task {
            let match = await PDFMatch.find(in: document, query: term, start: start, previous: range, backward: backward)
            guard !Task.isCancelled else { return }
            guard let match, let p = document.page(at: match.page), let sel = p.selection(for: match.range) else {
                HibiHaptics.warning()
                searchEmptyHint = true
                return
            }
            HibiHaptics.selection()
            result = sel
            viewer.go(to: sel)
            viewer.setCurrentSelection(sel, animate: true)
        }
    }
}

private extension View {
    @ViewBuilder
    func colorInvert(active: Bool) -> some View {
        if active { self.colorInvert() } else { self }
    }
}
