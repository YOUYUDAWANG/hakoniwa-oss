import AppKit
import Nuke
import NukeUI
import SwiftUI
import UniformTypeIdentifiers

// MARK: - True Adaptive PinPix Masonry Layout (macOS)

/// Pure deterministic shortest-column masonry geometry calculator (unit-testable).
struct MacMasonryGeometry: Sendable {
    struct Placement: Equatable, Sendable {
        let index: Int
        let frame: CGRect
    }

    let columns: Int
    let spacing: CGFloat
    let contentHeight: CGFloat
    let placements: [Placement]

    static func columnCount(forWidth width: CGFloat, minColumnWidth: CGFloat = 216, maxColumns: Int = 5) -> Int {
        guard width.isFinite, width > 0 else { return 3 }
        let raw = Int(floor((width + 10) / (minColumnWidth + 10)))
        return min(maxColumns, max(2, raw))
    }

    static func compute(
        aspectRatios: [CGFloat],
        containerWidth: CGFloat,
        spacing: CGFloat = 10,
        minColumnWidth: CGFloat = 216,
        maxColumns: Int = 5
    ) -> MacMasonryGeometry {
        let cols = columnCount(forWidth: containerWidth, minColumnWidth: minColumnWidth, maxColumns: maxColumns)
        let safeWidth = max(1, containerWidth)
        let colWidth = max(1, (safeWidth - spacing * CGFloat(cols - 1)) / CGFloat(cols))
        var colHeights = Array(repeating: CGFloat(0), count: cols)
        var placements: [Placement] = []
        placements.reserveCapacity(aspectRatios.count)

        for (index, rawRatio) in aspectRatios.enumerated() {
            var shortest = 0
            for c in 1..<cols where colHeights[c] < colHeights[shortest] {
                shortest = c
            }
            let clamped = min(max(rawRatio.isFinite && rawRatio > 0 ? rawRatio : 1.45, 0.56), 1.82)
            let height = max(1, (colWidth / clamped).rounded(.toNearestOrAwayFromZero))
            let x = CGFloat(shortest) * (colWidth + spacing)
            let y = colHeights[shortest]
            let frame = CGRect(x: x, y: y, width: colWidth, height: height)
            placements.append(Placement(index: index, frame: frame))
            colHeights[shortest] = frame.maxY + spacing
        }

        let maxH = max(0, (colHeights.max() ?? 0) - (placements.isEmpty ? 0 : spacing))
        return MacMasonryGeometry(
            columns: cols,
            spacing: spacing,
            contentHeight: maxH,
            placements: placements
        )
    }
}

/// SwiftUI Layout implementing true variable-aspect waterfall masonry with zero row-height waste.
struct MacMasonryLayout: Layout {
    var spacing: CGFloat = 10
    var minColumnWidth: CGFloat = 216
    var maxColumns: Int = 5

    struct CacheData {
        var width: CGFloat = -1
        var ratios: [CGFloat] = []
        var geometry: MacMasonryGeometry = MacMasonryGeometry(columns: 3, spacing: 10, contentHeight: 0, placements: [])
    }

    func makeCache(subviews: Subviews) -> CacheData { CacheData() }

    private func resolvedGeometry(for subviews: Subviews, width: CGFloat, cache: inout CacheData) -> MacMasonryGeometry {
        let ratios = subviews.map { $0[MacMasonryAspectRatioKey.self] }
        if abs(cache.width - width) < 0.5 && cache.ratios == ratios {
            return cache.geometry
        }
        let geom = MacMasonryGeometry.compute(
            aspectRatios: ratios,
            containerWidth: width,
            spacing: spacing,
            minColumnWidth: minColumnWidth,
            maxColumns: maxColumns
        )
        cache.width = width
        cache.ratios = ratios
        cache.geometry = geom
        return geom
    }

    func sizeThatFits(proposal: ProposedViewSize, subviews: Subviews, cache: inout CacheData) -> CGSize {
        let width = proposal.width ?? 900
        let geom = resolvedGeometry(for: subviews, width: width, cache: &cache)
        return CGSize(width: width, height: geom.contentHeight)
    }

    func placeSubviews(in bounds: CGRect, proposal: ProposedViewSize, subviews: Subviews, cache: inout CacheData) {
        let geom = resolvedGeometry(for: subviews, width: bounds.width, cache: &cache)
        for placement in geom.placements where placement.index < subviews.count {
            let f = placement.frame
            subviews[placement.index].place(
                at: CGPoint(x: bounds.minX + f.minX, y: bounds.minY + f.minY),
                anchor: .topLeading,
                proposal: ProposedViewSize(width: f.width, height: f.height)
            )
        }
    }
}

private struct MacMasonryAspectRatioKey: LayoutValueKey {
    static let defaultValue: CGFloat = 1.45
}

extension View {
    func macMasonryAspectRatio(_ ratio: CGFloat) -> some View {
        layoutValue(key: MacMasonryAspectRatioKey.self, value: ratio)
    }
}

// MARK: - Shared Export, Wallpaper & Deck Actions

@MainActor
enum MacArtExportHelper {
    static func resolvedURL(store: YinqiStore, path: String) -> URL? {
        let clean = path.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !clean.isEmpty else { return nil }
        if clean.hasPrefix("file:") && store.isDemoMode {
            return URL(string: clean)
        }
        if clean.hasPrefix("https://") || clean.hasPrefix("http://") {
            return URL(string: clean)
        }
        return store.library.http.absoluteURL(path: clean)
    }

    static func fetchOriginalImageData(store: YinqiStore, path: String) async throws -> Data {
        guard let url = resolvedURL(store: store, path: path) else {
            throw NSError(domain: "YinqiArtExport", code: 1, userInfo: [NSLocalizedDescriptionKey: "曲绘地址无效"])
        }
        let (data, _) = try await store.library.imagePipeline.data(for: ImageRequest(url: url))
        return data
    }

    static func imageExtension(for data: Data, fallbackPath: String) -> String {
        let bytes = [UInt8](data.prefix(12))
        if bytes.count >= 4 && bytes[0] == 0x89 && bytes[1] == 0x50 && bytes[2] == 0x4E && bytes[3] == 0x47 {
            return "png"
        }
        if bytes.count >= 3 && bytes[0] == 0xFF && bytes[1] == 0xD8 && bytes[2] == 0xFF {
            return "jpg"
        }
        if bytes.count >= 12 && bytes[0] == 0x52 && bytes[1] == 0x49 && bytes[2] == 0x46 && bytes[3] == 0x46
            && bytes[8] == 0x57 && bytes[9] == 0x45 && bytes[10] == 0x42 && bytes[11] == 0x50 {
            return "webp"
        }
        let ext = URL(fileURLWithPath: fallbackPath).pathExtension.lowercased()
        if ["png", "jpg", "jpeg", "webp"].contains(ext) { return ext }
        return "png"
    }

    static func sanitizedFileStem(_ raw: String) -> String {
        let forbidden = CharacterSet(charactersIn: "/:\\?%*|\"<>")
        let cleaned = raw.components(separatedBy: forbidden).joined(separator: "_")
            .trimmingCharacters(in: .whitespacesAndNewlines)
        return cleaned.isEmpty ? "song-art" : String(cleaned.prefix(64))
    }

    static func setAsDesktopWallpaper(store: YinqiStore, imageID: Int, title: String, path: String) async {
        do {
            let data = try await fetchOriginalImageData(store: store, path: path)
            let ext = imageExtension(for: data, fallbackPath: path)
            let appSupport = FileManager.default.urls(for: .applicationSupportDirectory, in: .userDomainMask)[0]
            let wallpaperDir = appSupport.appending(components: "Yinqi", "Wallpapers")
            try FileManager.default.createDirectory(at: wallpaperDir, withIntermediateDirectories: true)
            let fileURL = wallpaperDir.appending(component: "songart-\(imageID)-\(Int(Date().timeIntervalSince1970)).\(ext)")
            try data.write(to: fileURL, options: .atomic)
            guard let screen = NSApp.keyWindow?.screen ?? NSScreen.main ?? NSScreen.screens.first else {
                store.showToast("未找到可用显示器")
                return
            }
            try NSWorkspace.shared.setDesktopImageURL(fileURL, for: screen, options: [:])
            store.showToast("已将「\(title)」设为桌面壁纸")
        } catch {
            store.showToast("设置桌面壁纸失败")
        }
    }

    static func exportOriginalImage(store: YinqiStore, imageID: Int, title: String, path: String) async {
        do {
            let data = try await fetchOriginalImageData(store: store, path: path)
            let ext = imageExtension(for: data, fallbackPath: path)
            let panel = NSSavePanel()
            panel.canCreateDirectories = true
            panel.nameFieldStringValue = "\(sanitizedFileStem(title))-\(imageID).\(ext)"
            panel.allowedContentTypes = [.png, .jpeg, .webP]
            guard panel.runModal() == .OK, let dest = panel.url else { return }
            try data.write(to: dest, options: .atomic)
            store.showToast("已导出曲绘原图")
        } catch {
            store.showToast("导出原图失败")
        }
    }

    static func addToCharacterDeck(store: YinqiStore, song: Song, imageID: Int) async {
        await store.loadSongArtDeck(for: song)
        let current = store.currentSongArtDeck?.active
        var nextIDs = current?.imageIds ?? []
        if !nextIDs.contains(imageID) {
            nextIDs.append(imageID)
        }
        nextIDs = Array(nextIDs.suffix(SongArtDeckResponse.maxLockedLooks))
        let scope = (current?.scope == "artist") ? "artist" : "song"
        let charName = current?.characterName ?? ""
        _ = await store.saveSongArtDeck(
            for: song,
            scope: scope,
            characterName: charName,
            imageIDs: nextIDs,
            imageURLs: []
        )
    }
}

// MARK: - Scroll-Wheel Zoom Monitor Overlay (Framing Crop & Lightbox Inspect)

/// Captures scroll-wheel zoom gestures directly over the artwork canvas without hijacking outside scroll views.
struct MacCropWheelZoomOverlay: NSViewRepresentable {
    var enabled: Bool = true
    let onZoomDelta: (CGFloat) -> Void

    final class Coordinator {
        var monitor: Any?
        var enabled: Bool = true
        var onZoomDelta: ((CGFloat) -> Void)?
    }

    func makeCoordinator() -> Coordinator { Coordinator() }

    func makeNSView(context: Context) -> NSView {
        let view = NSView()
        let coordinator = context.coordinator
        coordinator.enabled = enabled
        coordinator.onZoomDelta = onZoomDelta
        coordinator.monitor = NSEvent.addLocalMonitorForEvents(matching: .scrollWheel) { [weak view, weak coordinator] event in
            let handled = MainActor.assumeIsolated {
                guard let coordinator, coordinator.enabled,
                      let view, let window = view.window, event.window === window,
                      !view.isHiddenOrHasHiddenAncestor,
                      view.bounds.contains(view.convert(event.locationInWindow, from: nil)),
                      event.scrollingDeltaY != 0,
                      let onZoomDelta = coordinator.onZoomDelta else { return false }
                let step = event.hasPreciseScrollingDeltas ? event.scrollingDeltaY * 0.008 : event.scrollingDeltaY * 0.06
                onZoomDelta(step)
                return true
            }
            return handled ? nil : event
        }
        return view
    }

    func updateNSView(_ nsView: NSView, context: Context) {
        context.coordinator.enabled = enabled
        context.coordinator.onZoomDelta = onZoomDelta
    }

    static func dismantleNSView(_ nsView: NSView, coordinator: Coordinator) {
        if let monitor = coordinator.monitor { NSEvent.removeMonitor(monitor) }
        coordinator.onZoomDelta = nil
    }
}

// MARK: - Vertical Editorial Lyric Column (macOS 竖排诗笺)

struct MacArtVerticalText: View {
    let text: String
    let color: Color
    var fontSize: CGFloat = 20
    var maxHeight: CGFloat = 340
    var shadowColor: Color = .black.opacity(0.45)

    private static let verticalMap: [Character: String] = [
        "ー": "︱", "—": "︱", "-": "︱", "…": "⋮", "〜": "⌇", "~": "⌇",
        "「": "﹁", "」": "﹂", "『": "﹃", "』": "﹄",
        "（": "︵", "）": "︶", "(": "︵", ")": "︶",
        "《": "︽", "》": "︾", "〈": "︿", "〉": "﹀"
    ]

    /// 自适应竖排分栏：绝不静默截断字符；行长超出默认 3 栏时平滑缩小字号并扩展至多 6 栏以完整保留整句歌词。
    static func layoutColumns(for text: String, fontSize: CGFloat, maxHeight: CGFloat) -> (fontSize: CGFloat, columns: [[String]]) {
        let trimmed = text.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !trimmed.isEmpty else { return (fontSize, []) }
        let mapped = trimmed.map { verticalMap[$0] ?? String($0) }
        let safeHeight = max(140, maxHeight)

        var resolvedSize = fontSize
        var charsPerCol = max(6, Int(floor(safeHeight / max(16, resolvedSize * 1.24))))
        // 若超过 3 栏，先适度收小字号（最低 14pt）以保持紧凑诗笺节奏；仍超出则自然增栏，绝不丢字
        while mapped.count > charsPerCol * 3 && resolvedSize > 14 {
            resolvedSize = max(14, resolvedSize - 2)
            charsPerCol = max(6, Int(floor(safeHeight / max(16, resolvedSize * 1.24))))
        }

        var result: [[String]] = []
        var cursor = 0
        while cursor < mapped.count {
            let end = min(mapped.count, cursor + charsPerCol)
            result.append(Array(mapped[cursor..<end]))
            cursor = end
        }
        return (resolvedSize, result)
    }

    var body: some View {
        let layout = Self.layoutColumns(for: text, fontSize: fontSize, maxHeight: maxHeight)
        if layout.columns.count > 6 {
            // 极端超长英文/说唱行（> ~100 字符）平滑退回横排多行展示，确保零截断
            Text(verbatim: text.trimmingCharacters(in: .whitespacesAndNewlines))
                .font(LyricTypography.mincho(size: max(14, layout.fontSize), bold: true))
                .foregroundStyle(color)
                .multilineTextAlignment(.leading)
                .frame(maxWidth: 280, alignment: .leading)
                .shadow(color: shadowColor, radius: 6, y: 2)
        } else {
            HStack(alignment: .top, spacing: layout.columns.count > 3 ? 7 : 10) {
                ForEach(Array(layout.columns.enumerated().reversed()), id: \.offset) { _, glyphs in
                    VStack(spacing: max(1.0, layout.fontSize * 0.09)) {
                        ForEach(Array(glyphs.enumerated()), id: \.offset) { _, glyph in
                            Text(verbatim: glyph)
                                .font(LyricTypography.mincho(size: layout.fontSize, bold: true))
                                .foregroundStyle(color)
                        }
                    }
                }
            }
            .shadow(color: shadowColor, radius: 6, y: 2)
        }
    }
}

// MARK: - Unified Rating, Positive/Negative Taste & Defect Feedback Editor

struct MacArtFeedbackEditor: View {
    let imageID: Int
    let songID: String?
    let initialRating: Int
    let initialTasteTags: [String]
    let initialDefects: [String]
    let store: YinqiStore
    var darkSurface: Bool = true
    var compact: Bool = false
    var onSaved: ((_ rating: Int, _ tasteTags: [String], _ defects: [String], _ archived: Bool) -> Void)? = nil

    @State private var selectedRating: Int
    @State private var selectedTaste: Set<String>
    @State private var selectedDefects: Set<String>
    @State private var isSubmitting = false

    private static let ratingTiers: [(value: Int, label: String, isBad: Bool)] = [
        (1, "很差", true),
        (2, "不好", true),
        (3, "普通", false),
        (4, "好", false),
        (5, "很好", false)
    ]

    private let defectRed = Color(red: 217 / 255, green: 56 / 255, blue: 72 / 255)
    private let negRose = Color(red: 235 / 255, green: 118 / 255, blue: 126 / 255)

    init(
        imageID: Int,
        songID: String?,
        initialRating: Int,
        initialTasteTags: [String],
        initialDefects: [String],
        store: YinqiStore,
        darkSurface: Bool = true,
        compact: Bool = false,
        onSaved: ((_ rating: Int, _ tasteTags: [String], _ defects: [String], _ archived: Bool) -> Void)? = nil
    ) {
        self.imageID = imageID
        self.songID = songID
        self.initialRating = initialRating
        self.initialTasteTags = initialTasteTags
        self.initialDefects = initialDefects
        self.store = store
        self.darkSurface = darkSurface
        self.compact = compact
        self.onSaved = onSaved
        _selectedRating = State(initialValue: initialRating)
        _selectedTaste = State(initialValue: Set(initialTasteTags))
        _selectedDefects = State(initialValue: Set(initialDefects))
    }

    private var primaryInk: Color { darkSurface ? .white : YinqiTheme.primary }
    private var secondaryInk: Color { darkSurface ? .white.opacity(0.64) : YinqiTheme.secondary }
    private var chipBaseBg: Color { darkSurface ? Color.white.opacity(0.09) : YinqiTheme.buttonSoft }
    private var chipBorder: Color { darkSurface ? Color.white.opacity(0.13) : YinqiTheme.hairline }
    private var amberAccent: Color { darkSurface ? YinqiTheme.amberOnDark : YinqiTheme.amber }

    private var positiveCount: Int {
        SongArtTasteTag.positiveTags.filter { selectedTaste.contains($0.rawValue) }.count
    }

    private var negativeCount: Int {
        SongArtTasteTag.negativeTags.filter { selectedTaste.contains($0.rawValue) }.count
    }

    var body: some View {
        VStack(alignment: .leading, spacing: compact ? 13 : 16) {
            // 5-tier rating
            VStack(alignment: .leading, spacing: 7) {
                HStack {
                    Text("好感评分")
                        .font(.system(size: 11.5, weight: .semibold))
                        .foregroundStyle(secondaryInk)
                    Spacer()
                    if selectedRating >= 4 {
                        Text("自动加入收藏")
                            .font(.system(size: 10.5, weight: .medium))
                            .foregroundStyle(amberAccent)
                    } else if selectedRating > 0 {
                        Button("清除") { selectedRating = 0 }
                            .font(.system(size: 10.5, weight: .medium))
                            .foregroundStyle(secondaryInk)
                            .buttonStyle(.plain)
                    }
                }

                HStack(spacing: 6) {
                    ForEach(Self.ratingTiers, id: \.value) { tier in
                        let active = selectedRating == tier.value
                        Button {
                            selectedRating = active ? 0 : tier.value
                        } label: {
                            Text(tier.label)
                                .font(.system(size: 12, weight: .semibold))
                                .foregroundStyle(
                                    active
                                        ? (tier.isBad ? .white : Color(red: 17 / 255, green: 17 / 255, blue: 16 / 255))
                                        : primaryInk.opacity(0.86)
                                )
                                .frame(maxWidth: .infinity)
                                .frame(height: 32)
                                .background(
                                    active
                                        ? (tier.isBad ? defectRed : amberAccent)
                                        : chipBaseBg,
                                    in: RoundedRectangle(cornerRadius: 9, style: .continuous)
                                )
                        }
                        .buttonStyle(.plain)
                    }
                }
            }

            // Positive taste tags
            VStack(alignment: .leading, spacing: 7) {
                HStack {
                    Text("戳中感觉")
                        .font(.system(size: 11.5, weight: .semibold))
                        .foregroundStyle(secondaryInk)
                    Spacer()
                    if positiveCount > 0 {
                        Text("已选 \(positiveCount)")
                            .font(.system(size: 11, weight: .semibold).monospacedDigit())
                            .foregroundStyle(amberAccent)
                    }
                }
                MacWrapChipLayout(horizontalSpacing: 6, verticalSpacing: 6) {
                    ForEach(SongArtTasteTag.positiveTags) { tag in
                        let active = selectedTaste.contains(tag.rawValue)
                        Button {
                            if active { selectedTaste.remove(tag.rawValue) } else { selectedTaste.insert(tag.rawValue) }
                        } label: {
                            Text(tag.label)
                                .font(.system(size: 12, weight: active ? .semibold : .medium))
                                .foregroundStyle(
                                    active
                                        ? (darkSurface ? Color(red: 1.0, green: 0.95, blue: 0.84) : YinqiTheme.primaryButtonFg)
                                        : primaryInk.opacity(0.86)
                                )
                                .padding(.horizontal, 11)
                                .frame(height: 27)
                                .fixedSize()
                                .background(
                                    active ? (darkSurface ? amberAccent.opacity(0.28) : amberAccent) : chipBaseBg,
                                    in: Capsule()
                                )
                                .overlay(
                                    Capsule().strokeBorder(active ? amberAccent.opacity(0.75) : chipBorder, lineWidth: active ? 1 : 0.5)
                                )
                        }
                        .buttonStyle(.plain)
                    }
                }
            }

            // Negative taste tags
            VStack(alignment: .leading, spacing: 7) {
                HStack {
                    Text("风格 / 比例避雷")
                        .font(.system(size: 11.5, weight: .semibold))
                        .foregroundStyle(secondaryInk)
                    Spacer()
                    if negativeCount > 0 {
                        Text("已选 \(negativeCount)")
                            .font(.system(size: 11, weight: .semibold).monospacedDigit())
                            .foregroundStyle(negRose)
                    }
                }
                MacWrapChipLayout(horizontalSpacing: 6, verticalSpacing: 6) {
                    ForEach(SongArtTasteTag.negativeTags) { tag in
                        let active = selectedTaste.contains(tag.rawValue)
                        Button {
                            if active { selectedTaste.remove(tag.rawValue) } else { selectedTaste.insert(tag.rawValue) }
                        } label: {
                            Text(tag.label)
                                .font(.system(size: 12, weight: active ? .semibold : .medium))
                                .foregroundStyle(
                                    active
                                        ? (darkSurface ? Color(red: 1.0, green: 0.88, blue: 0.90) : .white)
                                        : primaryInk.opacity(0.84)
                                )
                                .padding(.horizontal, 11)
                                .frame(height: 27)
                                .fixedSize()
                                .background(
                                    active ? (darkSurface ? negRose.opacity(0.30) : negRose) : chipBaseBg,
                                    in: Capsule()
                                )
                                .overlay(
                                    Capsule().strokeBorder(active ? negRose.opacity(0.75) : chipBorder, lineWidth: active ? 1 : 0.5)
                                )
                        }
                        .buttonStyle(.plain)
                    }
                }
            }

            // Defect tags
            VStack(alignment: .leading, spacing: 7) {
                HStack {
                    Text("畸形标注")
                        .font(.system(size: 11.5, weight: .semibold))
                        .foregroundStyle(secondaryInk)
                    Spacer()
                    if !selectedDefects.isEmpty {
                        Text("已选 \(selectedDefects.count)")
                            .font(.system(size: 11, weight: .semibold).monospacedDigit())
                            .foregroundStyle(defectRed)
                    }
                }
                MacWrapChipLayout(horizontalSpacing: 6, verticalSpacing: 6) {
                    ForEach(SongArtDefectTag.allCases) { tag in
                        let active = selectedDefects.contains(tag.rawValue)
                        Button {
                            if active { selectedDefects.remove(tag.rawValue) } else { selectedDefects.insert(tag.rawValue) }
                        } label: {
                            Text(tag.label)
                                .font(.system(size: 12, weight: active ? .semibold : .medium))
                                .foregroundStyle(active ? .white : primaryInk.opacity(0.84))
                                .padding(.horizontal, 11)
                                .frame(height: 27)
                                .fixedSize()
                                .background(
                                    active ? (darkSurface ? defectRed.opacity(0.46) : defectRed) : chipBaseBg,
                                    in: Capsule()
                                )
                                .overlay(
                                    Capsule().strokeBorder(active ? defectRed.opacity(0.85) : chipBorder, lineWidth: active ? 1 : 0.5)
                                )
                        }
                        .buttonStyle(.plain)
                    }
                }
            }

            // Dual Save / Archive-Defect Action Row
            HStack(spacing: 8) {
                Button {
                    submit(archive: false)
                } label: {
                    HStack(spacing: 6) {
                        if isSubmitting { ProgressView().controlSize(.mini) }
                        Text("保存评价")
                            .font(.system(size: 12.5, weight: .semibold))
                    }
                    .foregroundStyle(darkSurface ? Color(red: 17 / 255, green: 17 / 255, blue: 16 / 255) : YinqiTheme.primaryButtonFg)
                    .frame(maxWidth: .infinity)
                    .frame(height: 34)
                    .background(darkSurface ? .white : YinqiTheme.primaryButtonBg, in: Capsule())
                }
                .buttonStyle(.plain)
                .disabled(isSubmitting)

                Button {
                    submit(archive: true)
                } label: {
                    Text("标畸形并归档")
                        .font(.system(size: 12.5, weight: .semibold))
                        .foregroundStyle(.white)
                        .frame(maxWidth: .infinity)
                        .frame(height: 34)
                        .background(defectRed.opacity(selectedDefects.isEmpty ? 0.30 : 0.92), in: Capsule())
                }
                .buttonStyle(.plain)
                .disabled(isSubmitting || selectedDefects.isEmpty)
            }
            .padding(.top, 2)
        }
        .onChange(of: imageID) { _, _ in
            selectedRating = initialRating
            selectedTaste = Set(initialTasteTags)
            selectedDefects = Set(initialDefects)
        }
    }

    private func submit(archive: Bool) {
        guard !isSubmitting else { return }
        isSubmitting = true
        let tasteList = SongArtTasteTag.normalized(Array(selectedTaste))
        let defectList = SongArtDefectTag.allCases.map(\.rawValue).filter { selectedDefects.contains($0) }
        let ratingToSend: Int? = selectedRating > 0 ? selectedRating : (initialRating > 0 ? 0 : nil)
        Task {
            let ok = await store.saveSongArtFeedback(
                imageID: imageID,
                tasteTags: tasteList,
                defectTags: defectList,
                rating: ratingToSend,
                archive: archive,
                songID: songID
            )
            isSubmitting = false
            if ok {
                onSaved?(selectedRating, tasteList, defectList, archive)
            }
        }
    }
}

/// Modal sheet wrapping `MacArtFeedbackEditor` with an artwork thumbnail preview.
struct MacArtFeedbackSheet: View {
    let store: YinqiStore
    let imageID: Int
    let songID: String?
    let title: String
    let subtitle: String
    let imagePath: String
    let initialRating: Int
    let initialTasteTags: [String]
    let initialDefects: [String]
    var onSaved: ((_ rating: Int, _ tasteTags: [String], _ defects: [String], _ archived: Bool) -> Void)? = nil
    @Environment(\.dismiss) private var dismiss

    var body: some View {
        VStack(alignment: .leading, spacing: 18) {
            HStack(spacing: 12) {
                let url = MacArtExportHelper.resolvedURL(store: store, path: imagePath)
                LazyImage(url: url) { state in
                    if let img = state.image {
                        img.resizable().scaledToFill()
                    } else {
                        Color.white.opacity(0.08)
                    }
                }
                .pipeline(store.library.imagePipeline)
                .frame(width: 68, height: 46)
                .clipShape(.rect(cornerRadius: 8, style: .continuous))

                VStack(alignment: .leading, spacing: 2) {
                    Text("评价与标感觉")
                        .font(.system(size: 16, weight: .bold))
                        .foregroundStyle(.white)
                    Text([title, subtitle].filter { !$0.isEmpty }.joined(separator: " · "))
                        .font(.system(size: 12))
                        .foregroundStyle(.white.opacity(0.64))
                        .lineLimit(1)
                }
                Spacer()
                Button { dismiss() } label: {
                    Image(systemName: "xmark")
                        .font(.system(size: 11.5, weight: .semibold))
                        .foregroundStyle(.white.opacity(0.84))
                        .frame(width: 28, height: 28)
                        .background(.white.opacity(0.10), in: Circle())
                }
                .buttonStyle(.plain)
                .keyboardShortcut(.cancelAction)
            }

            Rectangle().fill(.white.opacity(0.12)).frame(height: 0.5)

            ScrollView {
                MacArtFeedbackEditor(
                    imageID: imageID,
                    songID: songID,
                    initialRating: initialRating,
                    initialTasteTags: initialTasteTags,
                    initialDefects: initialDefects,
                    store: store,
                    darkSurface: true,
                    onSaved: { rating, taste, defects, archived in
                        onSaved?(rating, taste, defects, archived)
                        dismiss()
                    }
                )
            }
            .scrollIndicators(.hidden)
        }
        .padding(22)
        .frame(width: 468, height: 575)
        .background(Color(red: 22 / 255, green: 22 / 255, blue: 21 / 255))
        .environment(\.colorScheme, .dark)
    }
}

/// Batch defect picker sheet for Gallery organize mode.
struct MacBatchDefectSheet: View {
    let count: Int
    let isSubmitting: Bool
    let onSubmit: ([String]) -> Void
    @Environment(\.dismiss) private var dismiss
    @State private var selected = Set<String>()

    private let defectRed = Color(red: 217 / 255, green: 56 / 255, blue: 72 / 255)

    var body: some View {
        VStack(alignment: .leading, spacing: 16) {
            HStack {
                Text("批量标畸形并归档（\(count) 张）")
                    .font(.system(size: 15.5, weight: .bold))
                    .foregroundStyle(.white)
                Spacer()
                Button { dismiss() } label: {
                    Image(systemName: "xmark")
                        .font(.system(size: 11.5, weight: .semibold))
                        .foregroundStyle(.white.opacity(0.84))
                        .frame(width: 28, height: 28)
                        .background(.white.opacity(0.10), in: Circle())
                }
                .buttonStyle(.plain)
                .keyboardShortcut(.cancelAction)
            }

            Text("选择共同问题后将统一标注并移入已归档，后续自动规避。")
                .font(.system(size: 12))
                .foregroundStyle(.white.opacity(0.64))

            MacWrapChipLayout(horizontalSpacing: 7, verticalSpacing: 7) {
                ForEach(SongArtDefectTag.allCases) { tag in
                    let active = selected.contains(tag.rawValue)
                    Button {
                        if active { selected.remove(tag.rawValue) } else { selected.insert(tag.rawValue) }
                    } label: {
                        Text(tag.label)
                            .font(.system(size: 12.5, weight: active ? .semibold : .medium))
                            .foregroundStyle(active ? .white : .white.opacity(0.84))
                            .padding(.horizontal, 12)
                            .frame(height: 30)
                            .background(active ? defectRed.opacity(0.55) : .white.opacity(0.10), in: Capsule())
                            .overlay(
                                Capsule().strokeBorder(active ? defectRed : .white.opacity(0.14), lineWidth: active ? 1 : 0.5)
                            )
                    }
                    .buttonStyle(.plain)
                }
            }

            Spacer(minLength: 4)

            HStack {
                Spacer()
                Button("取消") { dismiss() }
                    .buttonStyle(.plain)
                    .font(.system(size: 12.5, weight: .medium))
                    .foregroundStyle(.white.opacity(0.76))
                    .padding(.horizontal, 14)
                    .frame(height: 34)

                Button {
                    let tags = SongArtDefectTag.allCases.map(\.rawValue).filter { selected.contains($0) }
                    onSubmit(tags)
                } label: {
                    HStack(spacing: 6) {
                        if isSubmitting { ProgressView().controlSize(.mini) }
                        Text("确认归档 \(count) 张")
                            .font(.system(size: 12.5, weight: .semibold))
                    }
                    .foregroundStyle(.white)
                    .padding(.horizontal, 16)
                    .frame(height: 34)
                    .background(defectRed.opacity(selected.isEmpty ? 0.30 : 0.92), in: Capsule())
                }
                .buttonStyle(.plain)
                .disabled(selected.isEmpty || isSubmitting)
            }
        }
        .padding(22)
        .frame(width: 420, height: 270)
        .background(Color(red: 22 / 255, green: 22 / 255, blue: 21 / 255))
        .environment(\.colorScheme, .dark)
    }
}

// MARK: - Inline Quick Repair Bar (Stage & Lightbox)

struct MacArtInlineRepairBar: View {
    let target: SongArtRepairTarget
    let store: YinqiStore
    var onFollowStyle: ((String) -> Void)? = nil
    var onDismiss: () -> Void

    @State private var note = ""
    @State private var submitting = false
    @FocusState private var focused: Bool

    private var trimmedNote: String {
        note.trimmingCharacters(in: .whitespacesAndNewlines)
    }

    var body: some View {
        VStack(alignment: .leading, spacing: 10) {
            HStack(spacing: 10) {
                Label("局部修补", systemImage: "wand.and.stars")
                    .font(.system(size: 12.5, weight: .semibold))
                    .foregroundStyle(.white)

                if let style = target.styleLabel, !style.isEmpty {
                    Text(style)
                        .font(.system(size: 11.5))
                        .foregroundStyle(.white.opacity(0.58))
                        .lineLimit(1)
                }

                Spacer()

                if let onFollowStyle, let styleKey = target.styleKey, !styleKey.isEmpty {
                    Button {
                        onFollowStyle(styleKey)
                    } label: {
                        Text("沿用画风再画")
                            .font(.system(size: 11.5, weight: .semibold))
                            .foregroundStyle(YinqiTheme.amberOnDark)
                    }
                    .buttonStyle(.plain)
                }

                Button(action: onDismiss) {
                    Image(systemName: "xmark")
                        .font(.system(size: 11, weight: .semibold))
                        .foregroundStyle(.white.opacity(0.75))
                        .frame(width: 24, height: 24)
                        .background(.white.opacity(0.10), in: Circle())
                }
                .buttonStyle(.plain)
                .keyboardShortcut(.cancelAction)
            }

            HStack(spacing: 6) {
                ForEach(SongArtRepairChip.presets) { chip in
                    let active = SongArtRepairChip.containsChip(chip, in: note)
                    Button {
                        note = SongArtRepairChip.toggleChip(chip, in: note)
                    } label: {
                        Text(chip.label)
                            .font(.system(size: 11.5, weight: active ? .semibold : .medium))
                            .foregroundStyle(active ? Color(red: 17 / 255, green: 17 / 255, blue: 16 / 255) : .white.opacity(0.88))
                            .padding(.horizontal, 10)
                            .frame(height: 25)
                            .background(active ? YinqiTheme.amberOnDark : .white.opacity(0.12), in: Capsule())
                    }
                    .buttonStyle(.plain)
                }
            }

            HStack(spacing: 8) {
                TextField("描述要修补哪一处（如：修自然左手五指、保留原构图）…", text: $note)
                    .textFieldStyle(.plain)
                    .font(.system(size: 12.5))
                    .foregroundStyle(.white)
                    .focused($focused)
                    .padding(.horizontal, 12)
                    .frame(height: 32)
                    .background(.white.opacity(0.10), in: Capsule())
                    .onSubmit { submitRepair() }

                Button {
                    submitRepair()
                } label: {
                    HStack(spacing: 5) {
                        if submitting { ProgressView().controlSize(.mini) }
                        Text("提交修补")
                            .font(.system(size: 12, weight: .semibold))
                    }
                    .foregroundStyle(Color(red: 17 / 255, green: 17 / 255, blue: 16 / 255))
                    .padding(.horizontal, 14)
                    .frame(height: 32)
                    .background(.white.opacity(trimmedNote.isEmpty || submitting ? 0.35 : 0.96), in: Capsule())
                }
                .buttonStyle(.plain)
                .disabled(trimmedNote.isEmpty || submitting)
            }
        }
        .padding(.horizontal, 16)
        .padding(.vertical, 13)
        .frame(maxWidth: 620)
        .macLiquidGlass(in: RoundedRectangle(cornerRadius: 18, style: .continuous), interactive: true)
        .onAppear { focused = true }
    }

    private func submitRepair() {
        guard !trimmedNote.isEmpty, !submitting else { return }
        submitting = true
        let clean = trimmedNote
        Task {
            let ok = await store.repairSongArtImage(
                imageID: target.imageId,
                songID: target.songId,
                isPortrait: target.isPortrait,
                note: clean
            )
            submitting = false
            if ok {
                onDismiss()
            }
        }
    }
}

// MARK: - Visual Storyboard & 4-Panel Comic Strip Viewer (Zero Dialogue Bubbles)

struct MacStoryboardSheet: View {
    let song: Song
    let store: YinqiStore
    var initialStoryID: Int? = nil
    var onJumpToScene: ((Int, Int) -> Void)? = nil
    @Environment(\.dismiss) private var dismiss

    private enum InlineKind: Equatable { case redraw, branch }
    private struct InlineTarget: Equatable {
        let storyID: Int
        let sceneNo: Int
        let kind: InlineKind
    }

    @State private var selectedStoryID: Int?
    @State private var isStripMode = false
    @State private var inlineTarget: InlineTarget?
    @State private var inlineNote = ""
    @State private var isSubmitting = false
    @State private var isRetryingStory = false
    @State private var confirmDelete = false
    @FocusState private var inlineFocused: Bool

    private var stories: [SongArtStory] {
        store.stories(forLandscape: true)
    }

    private var currentStory: SongArtStory? {
        if let id = selectedStoryID, let hit = stories.first(where: { $0.id == id }) {
            return hit
        }
        if let active = store.activeStory(forLandscape: true) {
            return active
        }
        return stories.first
    }

    var body: some View {
        VStack(alignment: .leading, spacing: 0) {
            headerBar
                .padding(.horizontal, 22)
                .padding(.top, 18)
                .padding(.bottom, 12)

            Rectangle().fill(.white.opacity(0.12)).frame(height: 0.5)

            if let story = currentStory {
                if story.status == .failed && story.scenes.isEmpty {
                    VStack(spacing: 14) {
                        Image(systemName: "exclamationmark.triangle")
                            .font(.system(size: 30))
                            .foregroundStyle(Color(red: 0.94, green: 0.42, blue: 0.40))
                        Text(story.error.isEmpty ? "连续故事生成未完成，可重试生成" : story.error)
                            .font(.system(size: 13.5, weight: .medium))
                            .foregroundStyle(.white.opacity(0.84))
                            .multilineTextAlignment(.center)
                            .frame(maxWidth: 460)
                        MacArtSolidCTA(title: isRetryingStory ? "重试中…" : "重试生成", compact: true, disabled: isRetryingStory) {
                            guard !isRetryingStory else { return }
                            isRetryingStory = true
                            Task {
                                defer { isRetryingStory = false }
                                if let created = await store.retryFailedStory(story) {
                                    selectedStoryID = created.id
                                    isStripMode = (created.narrativeMode == .comic4)
                                }
                            }
                        }
                    }
                    .frame(maxWidth: .infinity, maxHeight: .infinity)
                } else {
                    ScrollView {
                        if isStripMode {
                            // 四格 / 连读纯画面模式：紧凑间距，零对白气泡、零隔断文字框
                            LazyVGrid(columns: [GridItem(.flexible(), spacing: 10), GridItem(.flexible(), spacing: 10)], spacing: 10) {
                                ForEach(displayScenes(for: story)) { scene in
                                    stripCard(scene: scene, story: story)
                                }
                            }
                            .padding(20)
                        } else {
                            // 分镜流模式：清晰大图 + 幕次标 + 完整摘要 + 原地分叉/重画
                            LazyVGrid(columns: [GridItem(.adaptive(minimum: 310), spacing: 16)], spacing: 18) {
                                ForEach(displayScenes(for: story)) { scene in
                                    storyboardCard(scene: scene, story: story)
                                }
                            }
                            .padding(22)
                        }
                    }
                    .scrollIndicators(.hidden)
                }
            } else {
                VStack(spacing: 12) {
                    Image(systemName: "film.stack")
                        .font(.system(size: 32))
                        .foregroundStyle(.white.opacity(0.42))
                    Text("这首歌还没有横屏连续故事")
                        .font(.system(size: 14, weight: .medium))
                        .foregroundStyle(.white.opacity(0.75))
                }
                .frame(maxWidth: .infinity, maxHeight: .infinity)
            }
        }
        .frame(minWidth: 740, idealWidth: 920, maxWidth: 1120, minHeight: 540, idealHeight: 680, maxHeight: 820)
        .background(Color(red: 19 / 255, green: 19 / 255, blue: 18 / 255))
        .environment(\.colorScheme, .dark)
        .onAppear {
            selectedStoryID = initialStoryID ?? store.activeStory(forLandscape: true)?.id ?? stories.first?.id
            if let cur = currentStory {
                isStripMode = (cur.narrativeMode == .comic4)
            }
        }
        .confirmationDialog("删除这条连续故事？", isPresented: $confirmDelete, titleVisibility: .visible) {
            if let story = currentStory {
                Button("彻底删除", role: .destructive) {
                    Task {
                        if await store.deleteStory(story), store.stories(forLandscape: true).isEmpty {
                            dismiss()
                        }
                    }
                }
            }
            Button("取消", role: .cancel) {}
        } message: {
            Text("会取消未完成的幕次并清理此故事记录。")
        }
    }

    private var headerBar: some View {
        HStack(spacing: 10) {
            VStack(alignment: .leading, spacing: 2) {
                Text(currentStory?.storyTitle.isEmpty == false ? currentStory!.storyTitle : "\(song.title) · 分镜板")
                    .font(.system(size: 16, weight: .bold))
                    .foregroundStyle(.white)
                    .lineLimit(1)
                if let story = currentStory {
                    Text("\(story.narrativeLabel) · \(story.readyCount)/\(story.sceneCount) 幕 · \(story.styleKey)")
                        .font(.system(size: 11.5))
                        .foregroundStyle(.white.opacity(0.60))
                }
            }

            Spacer(minLength: 8)

            if stories.count > 1 {
                ScrollView(.horizontal, showsIndicators: false) {
                    HStack(spacing: 6) {
                        ForEach(stories) { story in
                            let selected = story.id == currentStory?.id
                            Button {
                                selectedStoryID = story.id
                                isStripMode = (story.narrativeMode == .comic4)
                                inlineTarget = nil
                                store.selectActiveStory(story.id, forSong: song.id)
                            } label: {
                                HStack(spacing: 4) {
                                    if story.isInFlight {
                                        Circle().fill(YinqiTheme.amberOnDark).frame(width: 5, height: 5)
                                    }
                                    Text(story.branchLabel)
                                        .font(.system(size: 12, weight: selected ? .semibold : .medium))
                                }
                                .foregroundStyle(selected ? Color(red: 17 / 255, green: 17 / 255, blue: 16 / 255) : .white.opacity(0.84))
                                .padding(.horizontal, 11)
                                .frame(height: 27)
                                .background(selected ? .white : .white.opacity(0.11), in: Capsule())
                            }
                            .buttonStyle(.plain)
                        }
                    }
                }
                .frame(maxWidth: 260)
            }

            if currentStory != nil {
                Button {
                    withAnimation(.easeOut(duration: 0.16)) {
                        isStripMode.toggle()
                        if isStripMode { inlineTarget = nil }
                    }
                } label: {
                    Label(isStripMode ? "分镜流" : "纯画连读", systemImage: isStripMode ? "rectangle.grid.2x2" : "square.grid.2x2")
                        .font(.system(size: 12, weight: .medium))
                        .foregroundStyle(.white.opacity(0.90))
                        .padding(.horizontal, 11)
                        .frame(height: 28)
                        .background(.white.opacity(0.11), in: Capsule())
                }
                .buttonStyle(.plain)

                Button { confirmDelete = true } label: {
                    Image(systemName: "trash")
                        .font(.system(size: 12, weight: .medium))
                        .foregroundStyle(.white.opacity(0.74))
                        .frame(width: 28, height: 28)
                        .background(.white.opacity(0.10), in: Circle())
                }
                .buttonStyle(.plain)
                .help("删除此故事")
            }

            Button { dismiss() } label: {
                Image(systemName: "xmark")
                    .font(.system(size: 11.5, weight: .semibold))
                    .foregroundStyle(.white.opacity(0.88))
                    .frame(width: 28, height: 28)
                    .background(.white.opacity(0.12), in: Circle())
            }
            .buttonStyle(.plain)
            .keyboardShortcut(.cancelAction)
        }
    }

    private func displayScenes(for story: SongArtStory) -> [SongArtStoryScene] {
        let sorted = story.sortedScenes
        if !sorted.isEmpty { return sorted }
        let placeholderStatus: SongArtSceneStatus = story.status == .failed ? .failed : .pending
        return (1...max(1, story.sceneCount)).map { SongArtStoryScene(id: -$0, sceneNo: $0, status: placeholderStatus) }
    }

    private func stripCard(scene: SongArtStoryScene, story: SongArtStory) -> some View {
        Button {
            guard scene.isReady else { return }
            onJumpToScene?(story.id, scene.sceneNo)
            dismiss()
        } label: {
            sceneMediaFrame(scene: scene, compact: true)
        }
        .buttonStyle(.plain)
    }

    private func storyboardCard(scene: SongArtStoryScene, story: SongArtStory) -> some View {
        let isEditing = inlineTarget?.storyID == story.id && inlineTarget?.sceneNo == scene.sceneNo
        return VStack(alignment: .leading, spacing: 9) {
            Button {
                guard scene.isReady else { return }
                onJumpToScene?(story.id, scene.sceneNo)
                dismiss()
            } label: {
                sceneMediaFrame(scene: scene, compact: false)
            }
            .buttonStyle(.plain)

            HStack(alignment: .top, spacing: 8) {
                Text(scene.summary.isEmpty ? "第 \(scene.sceneNo) 幕" : scene.summary)
                    .font(.system(size: 12.5))
                    .foregroundStyle(.white.opacity(0.86))
                    .lineLimit(3)
                    .frame(maxWidth: .infinity, alignment: .leading)

                HStack(spacing: 6) {
                    if story.canRedraw(sceneNo: scene.sceneNo) {
                        Button("重画") {
                            toggleInline(storyID: story.id, sceneNo: scene.sceneNo, kind: .redraw)
                        }
                        .buttonStyle(.plain)
                        .font(.system(size: 11.5, weight: .medium))
                        .foregroundStyle(isEditing && inlineTarget?.kind == .redraw ? YinqiTheme.amberOnDark : .white.opacity(0.76))
                        .padding(.horizontal, 9)
                        .frame(height: 24)
                        .background(.white.opacity(0.10), in: Capsule())
                    }
                    if story.canBranch(fromScene: scene.sceneNo) {
                        Button("分叉") {
                            toggleInline(storyID: story.id, sceneNo: scene.sceneNo, kind: .branch)
                        }
                        .buttonStyle(.plain)
                        .font(.system(size: 11.5, weight: .medium))
                        .foregroundStyle(isEditing && inlineTarget?.kind == .branch ? YinqiTheme.amberOnDark : .white.opacity(0.76))
                        .padding(.horizontal, 9)
                        .frame(height: 24)
                        .background(.white.opacity(0.10), in: Capsule())
                    }
                }
            }

            if isEditing, let target = inlineTarget {
                HStack(spacing: 6) {
                    TextField(target.kind == .redraw ? "重画第 \(scene.sceneNo) 幕要求（可留空）" : "从第 \(scene.sceneNo) 幕分叉走向（可留空）", text: $inlineNote)
                        .textFieldStyle(.plain)
                        .font(.system(size: 12))
                        .foregroundStyle(.white)
                        .focused($inlineFocused)
                        .padding(.horizontal, 10)
                        .frame(height: 28)
                        .background(.white.opacity(0.10), in: Capsule())
                        .onSubmit { submitInline(story: story, target: target) }

                    Button {
                        submitInline(story: story, target: target)
                    } label: {
                        if isSubmitting {
                            ProgressView().controlSize(.mini).frame(width: 44, height: 28)
                        } else {
                            Text("提交")
                                .font(.system(size: 11.5, weight: .semibold))
                                .foregroundStyle(Color(red: 17 / 255, green: 17 / 255, blue: 16 / 255))
                                .padding(.horizontal, 12)
                                .frame(height: 28)
                                .background(YinqiTheme.amberOnDark, in: Capsule())
                        }
                    }
                    .buttonStyle(.plain)
                    .disabled(isSubmitting)
                }
            }
        }
    }

    private func sceneMediaFrame(scene: SongArtStoryScene, compact: Bool) -> some View {
        let path = scene.thumbUrl.isEmpty ? scene.url : scene.thumbUrl
        let url = MacArtExportHelper.resolvedURL(store: store, path: path)
        return Color.white.opacity(0.06)
            .aspectRatio(16.0 / 10.0, contentMode: .fit)
            .overlay {
                if scene.isReady, let url {
                    LazyImage(url: url) { state in
                        if let img = state.image {
                            img.resizable().scaledToFill()
                        } else {
                            ProgressView().controlSize(.small)
                        }
                    }
                    .pipeline(store.library.imagePipeline)
                } else if scene.isFailed {
                    VStack(spacing: 6) {
                        Image(systemName: "exclamationmark.triangle")
                            .font(.system(size: 18))
                            .foregroundStyle(Color(red: 0.94, green: 0.42, blue: 0.40))
                        Text("本幕生成失败")
                            .font(.system(size: 11.5, weight: .medium))
                            .foregroundStyle(.white.opacity(0.72))
                    }
                } else {
                    VStack(spacing: 6) {
                        ProgressView().controlSize(.small)
                        Text("绘制中…")
                            .font(.system(size: 11.5))
                            .foregroundStyle(.white.opacity(0.64))
                    }
                }
            }
            .overlay(alignment: .topLeading) {
                if !compact {
                    Text(String(format: "第 %02d 幕", scene.sceneNo))
                        .font(.system(size: 10.5, weight: .semibold).monospacedDigit())
                        .foregroundStyle(.white.opacity(0.92))
                        .padding(.horizontal, 8)
                        .padding(.vertical, 3.5)
                        .background(.black.opacity(0.56), in: Capsule())
                        .padding(8)
                }
            }
            .clipShape(.rect(cornerRadius: compact ? 8 : 12, style: .continuous))
            .overlay(
                RoundedRectangle(cornerRadius: compact ? 8 : 12, style: .continuous)
                    .strokeBorder(.white.opacity(0.10), lineWidth: 0.5)
            )
    }

    private func toggleInline(storyID: Int, sceneNo: Int, kind: InlineKind) {
        let next = InlineTarget(storyID: storyID, sceneNo: sceneNo, kind: kind)
        if inlineTarget == next {
            inlineTarget = nil
            inlineFocused = false
        } else {
            inlineTarget = next
            inlineNote = ""
            inlineFocused = true
        }
    }

    private func submitInline(story: SongArtStory, target: InlineTarget) {
        guard !isSubmitting else { return }
        isSubmitting = true
        let clean = inlineNote.trimmingCharacters(in: .whitespacesAndNewlines)
        Task {
            let result: SongArtStory?
            if target.kind == .redraw {
                result = await store.redrawStoryScene(story, sceneNo: target.sceneNo, note: clean)
            } else {
                result = await store.branchStory(story, fromScene: target.sceneNo, note: clean)
            }
            isSubmitting = false
            if result != nil {
                inlineTarget = nil
                inlineNote = ""
            }
        }
    }
}
