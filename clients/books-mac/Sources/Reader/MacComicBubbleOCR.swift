import AppKit
import CoreML
import SwiftUI
import Vision

/// 漫画页气泡 Vision OCR 识别引擎（支持日语/简繁中文/英语，纯本机离线，可单测）。
struct MacComicBubbleHit: Identifiable, Sendable, Equatable {
    let id = UUID()
    let text: String
    let confidence: Float
    let boundingBox: CGRect
}

enum MacComicBubbleOCR {
    /// 将 Vision 左下角归一化坐标 (0...1) 换算为 SwiftUI 左上角视图坐标。
    nonisolated static func viewRect(from normalizedBox: CGRect, in imageFrame: CGSize) -> CGRect {
        guard imageFrame.width > 1, imageFrame.height > 1 else { return .zero }
        let x = normalizedBox.minX * imageFrame.width
        let y = (1.0 - normalizedBox.maxY) * imageFrame.height
        let w = normalizedBox.width * imageFrame.width
        let h = normalizedBox.height * imageFrame.height
        return CGRect(x: x, y: y, width: w, height: h)
            .insetBy(dx: -3, dy: -2)
            .intersection(CGRect(origin: .zero, size: imageFrame))
    }

    nonisolated static func sortReadingOrder(_ hits: [MacComicBubbleHit]) -> [MacComicBubbleHit] {
        hits.sorted { a, b in
            if abs(a.boundingBox.midY - b.boundingBox.midY) > 0.08 {
                return a.boundingBox.midY > b.boundingBox.midY
            }
            return a.boundingBox.midX > b.boundingBox.midX
        }
    }

    nonisolated static func recognize(
        image: NSImage,
        languageHint: String = "ja",
        forceCPU: Bool = false
    ) async -> [MacComicBubbleHit] {
        guard let cg = image.shuxiCGImage else { return [] }
        return await Task.detached(priority: .userInitiated) {
            func run(level: VNRequestTextRecognitionLevel, cpuOnly: Bool) -> [MacComicBubbleHit]? {
                let req = VNRecognizeTextRequest()
                req.recognitionLevel = level
                req.usesLanguageCorrection = (level == .accurate)
                var langs: [String] = []
                if !languageHint.isEmpty { langs.append(languageHint) }
                for code in ["ja", "zh-Hans", "zh-Hant", "en-US"] where !langs.contains(code) {
                    langs.append(code)
                }
                req.recognitionLanguages = langs
                if cpuOnly {
                    if let stages = try? req.supportedComputeStageDevices {
                        for (stage, devs) in stages {
                            if let cpu = devs.first(where: { if case .cpu = $0 { return true }; return false }) {
                                req.setComputeDevice(cpu, for: stage)
                            }
                        }
                    }
                }
                let handler = VNImageRequestHandler(cgImage: cg, options: [:])
                do {
                    try handler.perform([req])
                    let obs = req.results ?? []
                    let hits: [MacComicBubbleHit] = obs.compactMap { o in
                        guard let best = o.topCandidates(1).first else { return nil }
                        let text = best.string.trimmingCharacters(in: .whitespacesAndNewlines)
                        guard !text.isEmpty else { return nil }
                        return MacComicBubbleHit(text: text, confidence: best.confidence, boundingBox: o.boundingBox)
                    }
                    return sortReadingOrder(hits)
                } catch {
                    return nil
                }
            }

            if !forceCPU, let primary = run(level: .accurate, cpuOnly: false), !primary.isEmpty {
                return primary
            }
            if let cpuAccurate = run(level: .accurate, cpuOnly: true), !cpuAccurate.isEmpty {
                return cpuAccurate
            }
            return run(level: .fast, cpuOnly: true) ?? []
        }.value
    }
}

struct MacComicOCRPage: Identifiable {
    let pageNumber: Int
    let image: NSImage
    var id: Int { pageNumber }
}

private struct MacComicOCRGroup: Identifiable {
    let pageNumber: Int
    let hits: [MacComicBubbleHit]
    var id: Int { pageNumber }
}

/// 漫画页气泡识字查词抽屉：识别当前页（双页模式同时识别左右对页）所有对白气泡 -> 点选即查离线词典 / macOS 系统词典 / 问小夏。
struct MacComicOCRDrawer: View {
    @Environment(ShuxiModel.self) private var life

    let comicTitle: String
    let pageLabel: String
    let pages: [MacComicOCRPage]
    let languageHint: String
    let onClose: () -> Void
    let onAskXiaoxia: (String) -> Void

    @State private var groups: [MacComicOCRGroup] = []
    @State private var scanning = false
    @State private var queryWord = ""
    @State private var offlineEntry: BookLookupEntry?
    @State private var systemDefinition: String?
    @State private var lookupSource = ""

    private var totalHitCount: Int {
        groups.reduce(0) { $0 + $1.hits.count }
    }

    var body: some View {
        VStack(alignment: .leading, spacing: 0) {
            HStack {
                Label("气泡识字查词", systemImage: "text.viewfinder")
                    .font(.system(size: 15, weight: .semibold))
                    .foregroundStyle(MacShuxiTheme.label)
                Spacer()
                Button(action: onClose) {
                    Image(systemName: "xmark")
                        .font(.system(size: 12, weight: .semibold))
                        .foregroundStyle(MacShuxiTheme.labelSecondary)
                }
                .buttonStyle(.plain)
            }
            .padding(16)

            Rectangle().fill(MacShuxiTheme.hairline).frame(height: 0.5)

            VStack(alignment: .leading, spacing: 8) {
                HStack(spacing: 6) {
                    TextField("输入或点击下方识别出的词查释义", text: $queryWord)
                        .textFieldStyle(.roundedBorder)
                        .font(.system(size: 12.5))
                        .onSubmit { runLookup(queryWord) }
                    Button("查词") { runLookup(queryWord) }
                        .controlSize(.small)
                        .disabled(queryWord.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty)
                }

                if let entry = offlineEntry {
                    VStack(alignment: .leading, spacing: 4) {
                        HStack(alignment: .firstTextBaseline, spacing: 6) {
                            Text(entry.surface)
                                .font(.system(size: 15, weight: .semibold, design: .serif))
                            if !entry.reading.isEmpty && entry.reading != entry.surface {
                                Text(entry.reading)
                                    .font(.system(size: 11.5))
                                    .foregroundStyle(MacShuxiTheme.labelSecondary)
                            }
                            if !lookupSource.isEmpty {
                                Text(lookupSource)
                                    .font(.system(size: 10))
                                    .foregroundStyle(MacShuxiTheme.labelTertiary)
                            }
                        }
                        if !entry.l1WithoutReadingPrefix.isEmpty {
                            Text(entry.l1WithoutReadingPrefix)
                                .font(.system(size: 12.5))
                                .foregroundStyle(MacShuxiTheme.label)
                        }
                        if !entry.senses.isEmpty {
                            Text(entry.senses.prefix(3).joined(separator: "；"))
                                .font(.system(size: 11.5))
                                .foregroundStyle(MacShuxiTheme.labelSecondary)
                        }
                    }
                    .padding(10)
                    .frame(maxWidth: .infinity, alignment: .leading)
                    .background(MacShuxiTheme.surfaceSubtle, in: RoundedRectangle(cornerRadius: 9, style: .continuous))
                } else if let sys = systemDefinition {
                    VStack(alignment: .leading, spacing: 4) {
                        Text("macOS 系统词典")
                            .font(.system(size: 10.5, weight: .semibold))
                            .foregroundStyle(MacShuxiTheme.labelTertiary)
                        Text(String(sys.prefix(240)))
                            .font(.system(size: 12))
                            .foregroundStyle(MacShuxiTheme.labelSecondary)
                            .lineLimit(5)
                    }
                    .padding(10)
                    .frame(maxWidth: .infinity, alignment: .leading)
                    .background(MacShuxiTheme.surfaceSubtle, in: RoundedRectangle(cornerRadius: 9, style: .continuous))
                }
            }
            .padding(14)

            Rectangle().fill(MacShuxiTheme.hairline).frame(height: 0.5)

            if scanning {
                HStack(spacing: 8) {
                    ProgressView().controlSize(.small)
                    Text(pages.count > 1 ? "正在识别当前双页对白气泡…" : "正在识别当前页漫画气泡…")
                        .font(.system(size: 12.5))
                        .foregroundStyle(MacShuxiTheme.labelSecondary)
                }
                .frame(maxWidth: .infinity, maxHeight: .infinity)
            } else if totalHitCount == 0 {
                VStack(spacing: 8) {
                    Text(pages.isEmpty ? "当前页画面尚未加载完成" : "当前页未识别到清晰对白文字")
                        .font(.system(size: 12.5))
                        .foregroundStyle(MacShuxiTheme.labelSecondary)
                    if !pages.isEmpty {
                        Button("重新识别") { Task { await scanPage() } }
                            .controlSize(.small)
                    }
                }
                .frame(maxWidth: .infinity, maxHeight: .infinity)
            } else {
                ScrollView {
                    LazyVStack(alignment: .leading, spacing: 0) {
                        ForEach(groups) { group in
                            if !group.hits.isEmpty {
                                if pages.count > 1 {
                                    Text("第 \(group.pageNumber) 页")
                                        .font(.system(size: 11, weight: .semibold))
                                        .foregroundStyle(MacShuxiTheme.labelTertiary)
                                        .padding(.horizontal, 14)
                                        .padding(.top, 10)
                                        .padding(.bottom, 4)
                                }
                                ForEach(Array(group.hits.enumerated()), id: \.element.id) { idx, hit in
                                    if idx > 0 { Rectangle().fill(MacShuxiTheme.hairline).frame(height: 0.5) }
                                    VStack(alignment: .leading, spacing: 6) {
                                        Button {
                                            queryWord = hit.text
                                            runLookup(hit.text)
                                        } label: {
                                            Text(hit.text)
                                                .font(.system(size: 13.5, design: .serif))
                                                .foregroundStyle(MacShuxiTheme.label)
                                                .frame(maxWidth: .infinity, alignment: .leading)
                                                .multilineTextAlignment(.leading)
                                        }
                                        .buttonStyle(.plain)

                                        HStack(spacing: 10) {
                                            Button("查词") {
                                                queryWord = hit.text
                                                runLookup(hit.text)
                                            }
                                            .font(.system(size: 11))
                                            .buttonStyle(.plain)
                                            .foregroundStyle(MacShuxiTheme.accentAdaptive)

                                            Button("复制") {
                                                NSPasteboard.general.clearContents()
                                                NSPasteboard.general.setString(hit.text, forType: .string)
                                                life.showNotice("已复制气泡文字")
                                            }
                                            .font(.system(size: 11))
                                            .buttonStyle(.plain)
                                            .foregroundStyle(MacShuxiTheme.labelSecondary)

                                            Button("问小夏") {
                                                onAskXiaoxia(hit.text)
                                            }
                                            .font(.system(size: 11))
                                            .buttonStyle(.plain)
                                            .foregroundStyle(MacShuxiTheme.labelSecondary)
                                        }
                                    }
                                    .padding(.horizontal, 14)
                                    .padding(.vertical, 10)
                                }
                            }
                        }
                    }
                }
            }
        }
        .task(id: pageLabel) {
            await scanPage()
        }
    }

    private func scanPage() async {
        guard !pages.isEmpty else { groups = []; return }
        scanning = true
        defer { scanning = false }
        var out: [MacComicOCRGroup] = []
        for item in pages {
            if Task.isCancelled { return }
            let recognized = await MacComicBubbleOCR.recognize(image: item.image, languageHint: languageHint)
            out.append(MacComicOCRGroup(pageNumber: item.pageNumber, hits: recognized))
        }
        if !Task.isCancelled {
            groups = out
        }
    }

    private func runLookup(_ raw: String) {
        let surface = raw.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !surface.isEmpty else { return }
        let dict = life.books.dictionary
        let lang = languageHint.isEmpty ? "ja" : String(languageHint.prefix(2)).lowercased()
        offlineEntry = dict.lookup(surface: surface, lang: lang)
            ?? dict.lookupPrefix(in: surface, lang: lang).entry
        lookupSource = dict.isInstalled ? "离线词典" : "内置词库"
        systemDefinition = MacSystemDictionary.lookup(surface)
    }
}

/// 漫画页内 OCR 气泡坐标直点查词覆层（对齐 iOS `ComicBubbleLookupOverlay` 交互体验）：
/// 直接贴合漫画页渲染区域，悬停高亮、点击气泡弹出就地释义卡（不误触发翻页）。
struct MacComicBubbleOverlayView: View {
    @Environment(ShuxiModel.self) private var life

    let hits: [MacComicBubbleHit]
    let languageHint: String
    let pageLabel: String
    let onAskXiaoxia: (String) -> Void
    let onOpenDrawer: () -> Void
    var onPopoverChange: ((Bool) -> Void)? = nil

    @State private var hoveredID: UUID?
    @State private var selectedHitID: UUID?

    private static let amber = Color(red: 0.90, green: 0.66, blue: 0.30)

    var body: some View {
        GeometryReader { geo in
            ZStack(alignment: .topLeading) {
                ForEach(hits) { hit in
                    let rect = MacComicBubbleOCR.viewRect(from: hit.boundingBox, in: geo.size)
                    if rect.width >= 8, rect.height >= 8 {
                        let isSelected = selectedHitID == hit.id
                        let isHovered = hoveredID == hit.id
                        Button {
                            selectedHitID = (selectedHitID == hit.id) ? nil : hit.id
                        } label: {
                            RoundedRectangle(cornerRadius: 5, style: .continuous)
                                .fill(Self.amber.opacity(isSelected ? 0.28 : (isHovered ? 0.18 : 0.08)))
                                .overlay(
                                    RoundedRectangle(cornerRadius: 5, style: .continuous)
                                        .stroke(Self.amber.opacity(isSelected ? 0.95 : (isHovered ? 0.78 : 0.45)), lineWidth: isSelected ? 1.8 : 1.0)
                                )
                                .frame(width: rect.width, height: rect.height)
                        }
                        .buttonStyle(.plain)
                        .offset(x: rect.minX, y: rect.minY)
                        .onHover { over in
                            hoveredID = over ? hit.id : (hoveredID == hit.id ? nil : hoveredID)
                        }
                        .help("点击查词：\(hit.text)")
                        .popover(
                            isPresented: Binding(
                                get: { selectedHitID == hit.id },
                                set: { if !$0 && selectedHitID == hit.id { selectedHitID = nil } }
                            ),
                            arrowEdge: .bottom
                        ) {
                            MacComicBubbleLookupPopover(
                                hit: hit,
                                languageHint: languageHint,
                                pageLabel: pageLabel,
                                onAskXiaoxia: { quote in
                                    selectedHitID = nil
                                    onAskXiaoxia(quote)
                                },
                                onOpenDrawer: {
                                    selectedHitID = nil
                                    onOpenDrawer()
                                }
                            )
                            .environment(life)
                        }
                    }
                }
            }
        }
        .onChange(of: selectedHitID) { _, next in
            onPopoverChange?(next != nil)
        }
        .onDisappear {
            onPopoverChange?(false)
        }
    }
}

private struct MacComicBubbleLookupPopover: View {
    @Environment(ShuxiModel.self) private var life

    let hit: MacComicBubbleHit
    let languageHint: String
    let pageLabel: String
    let onAskXiaoxia: (String) -> Void
    let onOpenDrawer: () -> Void

    @State private var query: String = ""
    @State private var matchedWord: String = ""
    @State private var offlineEntry: BookLookupEntry?
    @State private var systemDefinition: String?
    @State private var lookupSource = ""

    var body: some View {
        VStack(alignment: .leading, spacing: 10) {
            HStack {
                Text(pageLabel.isEmpty ? "气泡查词" : "气泡查词 · \(pageLabel)")
                    .font(.system(size: 11.5, weight: .semibold))
                    .foregroundStyle(MacShuxiTheme.labelSecondary)
                Spacer()
                if !lookupSource.isEmpty {
                    Text(lookupSource)
                        .font(.system(size: 10))
                        .foregroundStyle(MacShuxiTheme.labelTertiary)
                }
            }

            HStack(spacing: 6) {
                TextField("查词", text: $query)
                    .textFieldStyle(.roundedBorder)
                    .font(.system(size: 12))
                    .onSubmit { runLookup(query) }
                Button("查词") { runLookup(query) }
                    .controlSize(.small)
                    .disabled(query.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty)
            }

            if let entry = offlineEntry {
                VStack(alignment: .leading, spacing: 4) {
                    HStack(alignment: .firstTextBaseline, spacing: 6) {
                        Text(entry.surface.isEmpty ? matchedWord : entry.surface)
                            .font(.system(size: 16, weight: .semibold, design: .serif))
                        if !entry.reading.isEmpty && entry.reading != entry.surface {
                            Text(entry.reading)
                                .font(.system(size: 12))
                                .foregroundStyle(MacShuxiTheme.labelSecondary)
                        }
                        if !entry.jlpt.isEmpty {
                            Text(entry.jlpt)
                                .font(.system(size: 10, weight: .semibold, design: .monospaced))
                                .padding(.horizontal, 5)
                                .padding(.vertical, 1)
                                .background(MacShuxiTheme.surfaceSubtle, in: Capsule())
                        }
                    }
                    if !entry.l1WithoutReadingPrefix.isEmpty {
                        Text(entry.l1WithoutReadingPrefix)
                            .font(.system(size: 12.5))
                            .foregroundStyle(MacShuxiTheme.label)
                    }
                    if !entry.senses.isEmpty {
                        Text(entry.senses.prefix(3).joined(separator: "；"))
                            .font(.system(size: 11.5))
                            .foregroundStyle(MacShuxiTheme.labelSecondary)
                    }
                    if !entry.l2.isEmpty {
                        Text(entry.l2)
                            .font(.system(size: 11))
                            .foregroundStyle(MacShuxiTheme.labelSecondary)
                            .padding(8)
                            .frame(maxWidth: .infinity, alignment: .leading)
                            .background(MacShuxiTheme.surfaceSubtle, in: RoundedRectangle(cornerRadius: 7, style: .continuous))
                    }
                }
            } else if let sys = systemDefinition {
                VStack(alignment: .leading, spacing: 4) {
                    Text("macOS 系统词典")
                        .font(.system(size: 10.5, weight: .semibold))
                        .foregroundStyle(MacShuxiTheme.labelTertiary)
                    Text(String(sys.prefix(260)))
                        .font(.system(size: 12))
                        .foregroundStyle(MacShuxiTheme.labelSecondary)
                        .lineLimit(5)
                }
            } else {
                Text("未命中本地词典，可编辑上方词条、点击「问小夏」或到设置下载离线三语词典。")
                    .font(.system(size: 11.5))
                    .foregroundStyle(MacShuxiTheme.labelSecondary)
            }

            VStack(alignment: .leading, spacing: 4) {
                Text("识别台词")
                    .font(.system(size: 10.5, weight: .semibold))
                    .foregroundStyle(MacShuxiTheme.labelTertiary)
                Text(hit.text)
                    .font(.system(size: 13, design: .serif))
                    .foregroundStyle(MacShuxiTheme.label)
                    .textSelection(.enabled)
                    .padding(8)
                    .frame(maxWidth: .infinity, alignment: .leading)
                    .background(MacShuxiTheme.surfaceSubtle, in: RoundedRectangle(cornerRadius: 7, style: .continuous))
            }

            HStack(spacing: 8) {
                Button("复制") {
                    NSPasteboard.general.clearContents()
                    NSPasteboard.general.setString(hit.text, forType: .string)
                    life.showNotice("已复制气泡文字")
                }
                .controlSize(.small)

                Button("问小夏") {
                    onAskXiaoxia(hit.text)
                }
                .controlSize(.small)

                Spacer()

                Button("整页列表") {
                    onOpenDrawer()
                }
                .controlSize(.small)
                .buttonStyle(.borderless)
            }
        }
        .padding(14)
        .frame(width: 310)
        .onAppear {
            query = hit.text
            runLookup(hit.text)
        }
    }

    private func runLookup(_ raw: String) {
        let surface = raw.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !surface.isEmpty else { return }
        let dict = life.books.dictionary
        let lang = languageHint.isEmpty ? "ja" : String(languageHint.prefix(2)).lowercased()
        if let exact = dict.lookup(surface: surface, lang: lang) {
            matchedWord = exact.surface
            offlineEntry = exact
        } else {
            let prefix = dict.lookupPrefix(in: surface, lang: lang)
            matchedWord = prefix.matched.isEmpty ? surface : prefix.matched
            offlineEntry = prefix.entry
        }
        lookupSource = dict.isInstalled ? "离线词典" : "内置词库"
        systemDefinition = MacSystemDictionary.lookup(matchedWord) ?? MacSystemDictionary.lookup(surface)
    }
}
