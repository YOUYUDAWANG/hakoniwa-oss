import AppKit
import Nuke
import NukeUI
import SwiftUI

// MARK: - Hakoniwa-Style Frameless Floating Overlay Modes

enum MacArtDrawerMode: Equatable {
    case none
    case see
    case draw(inheritedStyleKey: String?, inheritedStyleLabel: String?)
    case idea(sourceImageID: Int?)
    case rules

    var isOpen: Bool { self != .none }

    var isSee: Bool {
        if case .see = self { return true }
        return false
    }

    var isDraw: Bool {
        if case .draw = self { return true }
        return false
    }

    var isIdea: Bool {
        if case .idea = self { return true }
        return false
    }

    var isRules: Bool {
        if case .rules = self { return true }
        return false
    }
}

/// Shared visual tokens matching Hakoniwa's "浮字留景" (frameless floating typography) aesthetic.
enum MacArtFloatTokens {
    static let ink = Color(red: 1.0, green: 252.0 / 255.0, blue: 246.0 / 255.0)
    static let solidFill = Color(red: 1.0, green: 253.0 / 255.0, blue: 248.0 / 255.0)
    static let onSolid = Color(red: 24.0 / 255.0, green: 23.0 / 255.0, blue: 21.0 / 255.0)
    static let warmAmber = Color(red: 240.0 / 255.0, green: 198.0 / 255.0, blue: 120.0 / 255.0)
    static let warmAmberInk = Color(red: 1.0, green: 246.0 / 255.0, blue: 224.0 / 255.0)
    static let softRose = Color(red: 235.0 / 255.0, green: 118.0 / 255.0, blue: 126.0 / 255.0)
    static let softRoseInk = Color(red: 1.0, green: 228.0 / 255.0, blue: 230.0 / 255.0)

    static let ratings: [(value: Int, label: String)] = [
        (1, "很差"), (2, "不好"), (3, "普通"), (4, "好"), (5, "很好")
    ]

    static let repairQuickChips: [(prompt: String, label: String)] = [
        ("删掉多余的手或手臂，只留正常两只手", "多余手/臂"),
        ("修补手指数量和姿态，保持五指自然清晰", "手指畸形"),
        ("修补手臂或裙腿与家具栏杆的穿模遮挡", "穿模遮挡"),
        ("把头颈朝向和五官修自然，不硬拧脖子", "脖子/五官"),
        ("头画大了，把人物改回约 6 头身精致小脸的正常比例", "头大/比例")
    ]

    static let extraPositiveFeedback = ["瞬间抓得好", "纸感舒服", "贴歌"]
    static let extraNegativeFeedback = ["人物太抢", "像摆拍", "画面太满"]
}

struct MacArtFloatTextButton: View {
    let title: String
    var systemImage: String? = nil
    var selected: Bool = false
    var prominent: Bool = false
    var muted: Bool = false
    var fontSize: CGFloat = 12.5
    var disabled: Bool = false
    let action: () -> Void

    @State private var hovered = false

    var body: some View {
        Button(action: action) {
            HStack(spacing: 4) {
                if let systemImage {
                    Image(systemName: systemImage)
                        .font(.system(size: max(10.5, fontSize - 1), weight: selected ? .semibold : .medium))
                }
                Text(title)
                    .font(.system(size: fontSize, weight: (selected || prominent) ? .bold : .medium))
                    .lineLimit(1)
            }
            .foregroundStyle(
                disabled ? MacArtFloatTokens.ink.opacity(0.32) :
                (selected || prominent) ? MacArtFloatTokens.ink :
                hovered ? MacArtFloatTokens.ink :
                MacArtFloatTokens.ink.opacity(muted ? 0.50 : 0.68)
            )
            .padding(.horizontal, 8)
            .padding(.vertical, 5)
            .background(
                selected ? MacArtFloatTokens.ink.opacity(0.16) :
                hovered && !disabled ? MacArtFloatTokens.ink.opacity(0.09) : Color.clear,
                in: RoundedRectangle(cornerRadius: 8, style: .continuous)
            )
            .contentShape(Rectangle())
        }
        .buttonStyle(.plain)
        .disabled(disabled)
        .onHover { hovered = $0 }
    }
}

struct MacArtSolidCTA: View {
    let title: String
    var systemImage: String? = nil
    var compact: Bool = false
    var disabled: Bool = false
    let action: () -> Void

    @State private var hovered = false

    var body: some View {
        Button(action: action) {
            HStack(spacing: 6) {
                if let systemImage {
                    Image(systemName: systemImage)
                        .font(.system(size: compact ? 11.5 : 12.5, weight: .semibold))
                }
                Text(title)
                    .font(.system(size: compact ? 12 : 13, weight: .bold))
                    .lineLimit(1)
            }
            .foregroundStyle(MacArtFloatTokens.onSolid)
            .padding(.horizontal, compact ? 14 : 18)
            .frame(height: compact ? 30 : 38)
            .background(
                MacArtFloatTokens.solidFill.opacity(disabled ? 0.45 : (hovered ? 1.0 : 0.94)),
                in: Capsule()
            )
            .shadow(color: .black.opacity(0.34), radius: 10, y: 4)
            .contentShape(Capsule())
        }
        .buttonStyle(.plain)
        .disabled(disabled)
        .onHover { hovered = $0 }
    }
}

// MARK: - 1. Frameless Centered "See" (看图) Bar

struct MacArtSeeDrawer: View {
    @Bindable var store: YinqiStore
    let song: Song
    let works: [SongArtImage]
    let current: SongArtImage?
    let carryingPrevSong: Bool
    let isFrameSynced: Bool
    let stories: [SongArtStory]
    let activeStoryID: Int?
    var escapeStepToken: Int = 0
    let onSelectArt: (SongArtImage) -> Void
    let onPlayStory: (SongArtStory) -> Void
    let onOpenStoryboard: (SongArtStory) -> Void
    let onInheritStyle: (String, String) -> Void
    let onReplayIdea: (SongArtImage) -> Void
    let onOpenQuickLook: () -> Void
    let onStartCrop: (SongArtImage) -> Void
    let onHideArt: () -> Void
    let onOpenGallery: () -> Void
    let onOpenRules: () -> Void
    let onDismiss: () -> Void

    @State private var moreOpen = false
    @State private var paramsOpen = false
    @State private var tasteOpen = false
    @State private var repairOpen = false
    @State private var repairDrafts: [Int: String] = [:]
    @State private var repairBusy = false
    @State private var angleBusy = false
    @State private var extraFeedbackExpanded = false
    @FocusState private var repairFocused: Bool

    private var coverID: Int? {
        store.songArtCoverID(forLandscape: true)
    }

    private var isPlayingStory: Bool {
        activeStoryID != nil
    }

    /// 单图写操作（评分/设封面/修补/裁切/归档）仅在非故事播放态、非跨曲暂留、且屏幕显示帧已同步到目标图时允许执行。
    private var canMutateCurrentArt: Bool {
        current != nil && !isPlayingStory && !carryingPrevSong && isFrameSynced
    }

    private var currentRepairBinding: Binding<String> {
        let id = current?.id ?? 0
        return Binding(
            get: { repairDrafts[id] ?? "" },
            set: { repairDrafts[id] = $0 }
        )
    }

    private var drawnIdeaCastText: String {
        guard let cast = current?.ideaCast, !cast.isEmpty else { return "" }
        return cast.keys.sorted().flatMap { cast[$0] ?? [] }.filter { !$0.isEmpty }.joined(separator: " × ")
    }

    var body: some View {
        VStack(spacing: 10) {
            if carryingPrevSong && works.isEmpty {
                Text("本曲暂无曲绘 · 舞台暂留上一首，仍可 ‹ › 切图或点右侧「画」")
                    .font(.system(size: 12, weight: .medium))
                    .foregroundStyle(MacArtFloatTokens.ink.opacity(0.76))
                    .shadow(color: .black.opacity(0.75), radius: 3, y: 1)
            } else if isPlayingStory {
                Text("正在播放连续故事 · 点下方缩略图切回单图后可打分、修补与裁切")
                    .font(.system(size: 12, weight: .medium))
                    .foregroundStyle(MacArtFloatTokens.warmAmberInk.opacity(0.88))
                    .shadow(color: .black.opacity(0.75), radius: 3, y: 1)
            } else if current != nil && !isFrameSynced {
                Text("正在加载这张曲绘，完成后可操作…")
                    .font(.system(size: 11.5, weight: .medium))
                    .foregroundStyle(MacArtFloatTokens.ink.opacity(0.68))
                    .shadow(color: .black.opacity(0.75), radius: 3, y: 1)
            }

            // Story shelf (if song has continuous stories)
            if !stories.isEmpty {
                HStack(spacing: 6) {
                    Text("连续故事")
                        .font(.system(size: 11.5, weight: .medium))
                        .foregroundStyle(MacArtFloatTokens.ink.opacity(0.54))
                    ForEach(stories.prefix(4)) { st in
                        let selected = activeStoryID == st.id
                        MacArtFloatTextButton(
                            title: "\(st.storyTitle.isEmpty ? st.narrativeLabel : st.storyTitle) · \(st.readyCount)/\(st.sceneCount)",
                            selected: selected,
                            fontSize: 12
                        ) {
                            onPlayStory(st)
                        }
                    }
                    if let targetStory = stories.first(where: { $0.id == activeStoryID }) ?? stories.first {
                        MacArtFloatTextButton(title: "故事板", fontSize: 12) {
                            onOpenStoryboard(targetStory)
                        }
                    }
                }
            }

            // Original-aspect horizontal filmstrip (height: 86pt, zero crop, centered when fitting!)
            if !works.isEmpty {
                ViewThatFits(in: .horizontal) {
                    HStack(spacing: 8) {
                        ForEach(works) { art in
                            filmstripThumb(art)
                        }
                    }
                    .padding(.horizontal, 8)
                    .padding(.vertical, 4)

                    ScrollViewReader { proxy in
                        ScrollView(.horizontal, showsIndicators: false) {
                            HStack(spacing: 8) {
                                ForEach(works) { art in
                                    filmstripThumb(art)
                                        .id(art.id)
                                }
                            }
                            .padding(.horizontal, 8)
                            .padding(.vertical, 4)
                        }
                        .frame(maxWidth: 830)
                        .onAppear {
                            if let cur = current {
                                proxy.scrollTo(cur.id, anchor: .center)
                            }
                        }
                        .onChange(of: current?.id) { _, newID in
                            if let newID {
                                withAnimation(.easeOut(duration: 0.18)) {
                                    proxy.scrollTo(newID, anchor: .center)
                                }
                            }
                        }
                    }
                }
            }

            // Expandable inline Creation Params sheet
            if paramsOpen, let art = current {
                paramsSection(art)
                    .transition(.opacity.combined(with: .move(edge: .bottom)))
            }

            // Expandable inline Taste / Defect floating rows
            if tasteOpen, let art = current {
                tasteSection(art)
                    .transition(.opacity.combined(with: .move(edge: .bottom)))
            }

            // Expandable inline Seamless Repair bar
            if repairOpen, let art = current {
                repairSection(art)
                    .transition(.opacity.combined(with: .move(edge: .bottom)))
            }

            // Optional form · style readback & secondary action row
            if moreOpen {
                if let art = current {
                    let metaParts = [art.formLabel, art.styleLabel].compactMap { $0 }.filter { !$0.isEmpty }
                    if !metaParts.isEmpty {
                        Text(metaParts.joined(separator: " · "))
                            .font(.system(size: 11.5, weight: .medium))
                            .foregroundStyle(MacArtFloatTokens.ink.opacity(0.60))
                            .shadow(color: .black.opacity(0.75), radius: 3, y: 1)
                    }
                }

                secondaryActionsRow
                    .transition(.opacity.combined(with: .move(edge: .bottom)))
            }

            if !drawnIdeaCastText.isEmpty {
                Text("本次抽到 · \(drawnIdeaCastText)")
                    .font(.system(size: 11.5, weight: .medium))
                    .foregroundStyle(MacArtFloatTokens.ink.opacity(0.62))
                    .lineLimit(1)
                    .shadow(color: .black.opacity(0.75), radius: 3, y: 1)
            }

            // Primary frameless action row: 1-5 rating | 设为封面 | 沿用画风 | 大图 | 更多
            primaryActionsRow
        }
        .frame(maxWidth: 830)
        .padding(.horizontal, 16)
        .padding(.bottom, 6)
        .animation(.easeOut(duration: 0.16), value: moreOpen)
        .animation(.easeOut(duration: 0.16), value: paramsOpen)
        .animation(.easeOut(duration: 0.16), value: tasteOpen)
        .animation(.easeOut(duration: 0.16), value: repairOpen)
        .onChange(of: escapeStepToken) { _, _ in
            if paramsOpen || tasteOpen || repairOpen {
                paramsOpen = false
                tasteOpen = false
                repairOpen = false
                repairFocused = false
            } else if moreOpen {
                moreOpen = false
            } else {
                onDismiss()
            }
        }
    }

    private func filmstripThumb(_ art: SongArtImage) -> some View {
        let isShown = art.id == current?.id
        let isCover = coverID == art.id
        let ratio: CGFloat = {
            if let w = art.width, let h = art.height, w > 0, h > 0 {
                return min(2.2, max(0.55, CGFloat(w) / CGFloat(h)))
            }
            return 1.5
        }()
        let height: CGFloat = 86
        let width = (height * ratio).rounded()
        let url = MacArtExportHelper.resolvedURL(store: store, path: art.thumbUrl ?? art.url)

        return MacArtFilmstripCard(
            url: url,
            pipeline: store.library.imagePipeline,
            width: width,
            height: height,
            isShown: isShown,
            isCover: isCover,
            styleLabel: art.styleLabel
        ) {
            onSelectArt(art)
        }
    }

    private var primaryActionsRow: some View {
        HStack(spacing: 4) {
            if let art = current {
                // Direct 5-tier rating buttons (no modal!)
                HStack(spacing: 1) {
                    ForEach(MacArtFloatTokens.ratings, id: \.value) { item in
                        let active = (art.rating ?? 0) == item.value
                        MacArtFloatTextButton(
                            title: item.label,
                            selected: active,
                            fontSize: 12.5,
                            disabled: !canMutateCurrentArt
                        ) {
                            Task {
                                _ = await store.saveSongArtFeedback(
                                    imageID: art.id,
                                    tasteTags: art.tasteTags,
                                    defectTags: art.defectTags,
                                    rating: item.value,
                                    songID: song.id
                                )
                            }
                        }
                    }
                }
                .padding(.trailing, 10)

                let isCov = coverID == art.id
                MacArtFloatTextButton(title: isCov ? "取消封面" : "设为封面", selected: isCov, fontSize: 12.5, disabled: !canMutateCurrentArt) {
                    if isCov {
                        store.unpinSongArtCover(songID: song.id, isPortrait: false, song: song)
                    } else {
                        store.pinSongArtWithOrientation(songID: song.id, imageID: art.id, isPortrait: false, song: song)
                    }
                }

                if let styleKey = art.styleKey, !styleKey.isEmpty {
                    let styleLabel = art.styleLabel ?? SongArtStyleFamily.label(forKey: styleKey, in: store.songArtSettings?.styleCatalog ?? [])
                    MacArtFloatTextButton(title: "沿用画风", fontSize: 12.5, disabled: !canMutateCurrentArt) {
                        onInheritStyle(styleKey, styleLabel)
                    }
                }
            }

            if !works.isEmpty {
                MacArtFloatTextButton(title: "大图", fontSize: 12.5) {
                    onOpenQuickLook()
                }
            }

            MacArtFloatTextButton(
                title: "更多",
                selected: moreOpen,
                fontSize: 12.5
            ) {
                moreOpen.toggle()
                if !moreOpen {
                    paramsOpen = false
                    tasteOpen = false
                    repairOpen = false
                }
            }
        }
    }

    private var secondaryActionsRow: some View {
        HStack(spacing: 4) {
            if let art = current {
                MacArtFloatTextButton(
                    title: "参数",
                    selected: paramsOpen,
                    fontSize: 12
                ) {
                    paramsOpen.toggle()
                    if paramsOpen {
                        tasteOpen = false
                        repairOpen = false
                    }
                }

                let tagCount = art.tasteTags.count + art.defectTags.count
                MacArtFloatTextButton(
                    title: tagCount > 0 ? "标感觉 · \(tagCount)" : "标感觉",
                    selected: tasteOpen,
                    fontSize: 12,
                    disabled: !canMutateCurrentArt
                ) {
                    tasteOpen.toggle()
                    if tasteOpen {
                        paramsOpen = false
                        repairOpen = false
                    }
                }

                MacArtFloatTextButton(title: "修补", selected: repairOpen, fontSize: 12, disabled: !canMutateCurrentArt) {
                    repairOpen.toggle()
                    if repairOpen {
                        paramsOpen = false
                        tasteOpen = false
                        repairFocused = true
                    }
                }

                if art.styleKey != nil {
                    MacArtFloatTextButton(
                        title: angleBusy ? "排画中…" : "换个角度画 1 张",
                        fontSize: 12,
                        disabled: angleBusy || !canMutateCurrentArt
                    ) {
                        angleBusy = true
                        Task {
                            _ = await store.submitAngleVariation(for: song, source: art, preset: .desktop3x2)
                            angleBusy = false
                        }
                    }
                }

                if !drawnIdeaCastText.isEmpty {
                    MacArtFloatTextButton(title: "用这组再演", fontSize: 12, disabled: !canMutateCurrentArt) {
                        onReplayIdea(art)
                    }
                }

                MacArtFloatTextButton(title: "裁切取景", fontSize: 12, disabled: !canMutateCurrentArt) {
                    onStartCrop(art)
                }

                MacArtFloatTextButton(title: "设为壁纸", fontSize: 12, disabled: !canMutateCurrentArt) {
                    Task { await MacArtExportHelper.setAsDesktopWallpaper(store: store, imageID: art.id, title: song.title, path: art.url) }
                }

                MacArtFloatTextButton(title: "导出原图", fontSize: 12, disabled: !canMutateCurrentArt) {
                    Task { await MacArtExportHelper.exportOriginalImage(store: store, imageID: art.id, title: song.title, path: art.url) }
                }

                MacArtFloatTextButton(title: "归档隐藏", fontSize: 12, disabled: !canMutateCurrentArt) {
                    Task { _ = await store.archiveSongArtImage(imageID: art.id, archived: true, songID: song.id) }
                }
            }

            MacArtFloatTextButton(title: "撤下", fontSize: 12) {
                onHideArt()
            }

            MacArtFloatTextButton(title: "画册", fontSize: 12) {
                onOpenGallery()
            }

            MacArtFloatTextButton(title: "默认规则", fontSize: 12) {
                onOpenRules()
            }
        }
    }

    private func paramsSection(_ art: SongArtImage) -> some View {
        VStack(alignment: .leading, spacing: 6) {
            Text("创作参数")
                .font(.system(size: 11, weight: .semibold))
                .foregroundStyle(MacArtFloatTokens.ink.opacity(0.60))
            MacArtCreationParamsGrid(params: art.displayCreationParams)
        }
        .frame(maxWidth: 460, alignment: .leading)
        .padding(.horizontal, 16)
        .padding(.vertical, 11)
        .background(Color(red: 18 / 255, green: 17 / 255, blue: 16 / 255).opacity(0.84), in: RoundedRectangle(cornerRadius: 14, style: .continuous))
        .overlay(RoundedRectangle(cornerRadius: 14).strokeBorder(Color.white.opacity(0.14), lineWidth: 0.7))
    }

    private func tasteSection(_ art: SongArtImage) -> some View {
        let activeTaste = Set(art.tasteTags)
        let activeDefects = Set(art.defectTags)
        let hasExtra = (MacArtFloatTokens.extraPositiveFeedback + MacArtFloatTokens.extraNegativeFeedback)
            .contains { activeTaste.contains($0) }

        return VStack(spacing: 6) {
            MacWrapChipLayout(horizontalSpacing: 6, verticalSpacing: 6) {
                ForEach(SongArtTasteTag.positiveTags) { tag in
                    tastePill(tag.label, selected: activeTaste.contains(tag.label), positive: true) {
                        toggleTaste(tag.label, on: art)
                    }
                }
            }
            .frame(maxWidth: 640)

            MacWrapChipLayout(horizontalSpacing: 6, verticalSpacing: 6) {
                ForEach(SongArtTasteTag.negativeTags) { tag in
                    tastePill(tag.label, selected: activeTaste.contains(tag.label), positive: false) {
                        toggleTaste(tag.label, on: art)
                    }
                }
                ForEach(SongArtDefectTag.allCases) { defect in
                    tastePill(defect.label, selected: activeDefects.contains(defect.label), positive: false) {
                        toggleDefect(defect.label, on: art)
                    }
                }
            }
            .frame(maxWidth: 640)

            if extraFeedbackExpanded || hasExtra {
                MacWrapChipLayout(horizontalSpacing: 6, verticalSpacing: 6) {
                    ForEach(MacArtFloatTokens.extraPositiveFeedback, id: \.self) { tag in
                        tastePill(tag, selected: activeTaste.contains(tag), positive: true) {
                            toggleTaste(tag, on: art)
                        }
                    }
                    ForEach(MacArtFloatTokens.extraNegativeFeedback, id: \.self) { tag in
                        tastePill(tag, selected: activeTaste.contains(tag), positive: false) {
                            toggleTaste(tag, on: art)
                        }
                    }
                }
                .frame(maxWidth: 640)
            } else {
                MacArtFloatTextButton(title: "更多反馈 ▾", muted: true, fontSize: 11.5) {
                    extraFeedbackExpanded = true
                }
            }
        }
        .padding(.bottom, 4)
    }

    private func tastePill(_ title: String, selected: Bool, positive: Bool, action: @escaping () -> Void) -> some View {
        Button(action: action) {
            Text(title)
                .font(.system(size: 12, weight: selected ? .bold : .medium))
                .foregroundStyle(
                    selected
                        ? (positive ? MacArtFloatTokens.warmAmberInk : MacArtFloatTokens.softRoseInk)
                        : MacArtFloatTokens.ink.opacity(0.76)
                )
                .padding(.horizontal, 10)
                .padding(.vertical, 4)
                .background(
                    selected
                        ? (positive ? MacArtFloatTokens.warmAmber.opacity(0.26) : MacArtFloatTokens.softRose.opacity(0.26))
                        : MacArtFloatTokens.ink.opacity(0.08),
                    in: Capsule()
                )
                .shadow(color: .black.opacity(0.55), radius: 2, y: 1)
        }
        .buttonStyle(.plain)
    }

    private func toggleTaste(_ tag: String, on art: SongArtImage) {
        var next = art.tasteTags
        if let idx = next.firstIndex(of: tag) {
            next.remove(at: idx)
        } else {
            next.append(tag)
        }
        Task {
            _ = await store.saveSongArtFeedback(
                imageID: art.id,
                tasteTags: next,
                defectTags: art.defectTags,
                rating: art.rating,
                songID: song.id
            )
        }
    }

    private func toggleDefect(_ tag: String, on art: SongArtImage) {
        var next = art.defectTags
        if let idx = next.firstIndex(of: tag) {
            next.remove(at: idx)
        } else {
            next.append(tag)
        }
        Task {
            _ = await store.saveSongArtFeedback(
                imageID: art.id,
                tasteTags: art.tasteTags,
                defectTags: next,
                rating: art.rating,
                songID: song.id
            )
        }
    }

    private func repairSection(_ art: SongArtImage) -> some View {
        VStack(spacing: 6) {
            HStack(spacing: 4) {
                ForEach(MacArtFloatTokens.repairQuickChips, id: \.label) { chip in
                    MacArtFloatTextButton(title: chip.label, fontSize: 11.5, disabled: repairBusy) {
                        repairDrafts[art.id] = chip.prompt
                        repairFocused = true
                    }
                }
            }

            HStack(spacing: 8) {
                TextField("哪里画歪了？例：删掉长椅上多余的手", text: currentRepairBinding)
                    .textFieldStyle(.plain)
                    .font(.system(size: 13))
                    .foregroundStyle(MacArtFloatTokens.ink)
                    .focused($repairFocused)
                    .padding(.vertical, 6)
                    .overlay(alignment: .bottom) {
                        Rectangle()
                            .fill(MacArtFloatTokens.ink.opacity(0.26))
                            .frame(height: 1)
                    }
                    .onSubmit { submitRepair(art) }

                MacArtSolidCTA(
                    title: repairBusy ? "提交中…" : "修补",
                    compact: true,
                    disabled: repairBusy || currentRepairBinding.wrappedValue.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty
                ) {
                    submitRepair(art)
                }
            }
            .frame(maxWidth: 520)
        }
        .padding(.bottom, 4)
    }

    private func submitRepair(_ art: SongArtImage) {
        let note = (repairDrafts[art.id] ?? "").trimmingCharacters(in: .whitespacesAndNewlines)
        guard !note.isEmpty, !repairBusy else { return }
        repairBusy = true
        Task {
            let ok = await store.repairSongArtImage(imageID: art.id, songID: song.id, isPortrait: false, note: note)
            repairBusy = false
            if ok {
                repairDrafts.removeValue(forKey: art.id)
                repairOpen = false
            }
        }
    }
}

private struct MacArtFilmstripCard: View {
    let url: URL?
    let pipeline: ImagePipeline
    let width: CGFloat
    let height: CGFloat
    let isShown: Bool
    let isCover: Bool
    let styleLabel: String?
    let action: () -> Void

    @State private var hovered = false

    var body: some View {
        Button(action: action) {
            ZStack {
                Color.white.opacity(0.08)
                if let url {
                    LazyImage(url: url) { state in
                        if let img = state.image {
                            img.resizable().scaledToFit()
                        }
                    }
                    .pipeline(pipeline)
                    .processors([.resize(size: CGSize(width: max(120, width * 2), height: height * 2), contentMode: .aspectFill)])
                }
            }
            .frame(width: width, height: height)
            .clipShape(.rect(cornerRadius: 8, style: .continuous))
            .overlay(
                RoundedRectangle(cornerRadius: 8, style: .continuous)
                    .strokeBorder(
                        isShown ? MacArtFloatTokens.solidFill : (hovered ? MacArtFloatTokens.ink.opacity(0.55) : MacArtFloatTokens.ink.opacity(0.16)),
                        lineWidth: isShown ? 2 : 0.75
                    )
            )
            .overlay(alignment: .bottomLeading) {
                if isCover {
                    HStack(spacing: 3) {
                        Image(systemName: "pin.fill")
                            .font(.system(size: 8.5, weight: .bold))
                        Text("封面")
                            .font(.system(size: 9.5, weight: .semibold))
                    }
                    .foregroundStyle(MacArtFloatTokens.warmAmberInk)
                    .padding(.horizontal, 6)
                    .padding(.vertical, 2)
                    .background(.black.opacity(0.62), in: Capsule())
                    .padding(5)
                } else if hovered, !isShown, let styleLabel, !styleLabel.isEmpty {
                    Text(styleLabel)
                        .font(.system(size: 9.5, weight: .medium))
                        .foregroundStyle(MacArtFloatTokens.ink)
                        .lineLimit(1)
                        .padding(.horizontal, 6)
                        .padding(.vertical, 2)
                        .background(.black.opacity(0.62), in: Capsule())
                        .padding(5)
                }
            }
            .scaleEffect(isShown ? 1.02 : (hovered ? 1.01 : 0.97))
            .opacity(isShown || hovered ? 1.0 : 0.78)
            .shadow(color: .black.opacity(0.42), radius: 10, y: 4)
        }
        .buttonStyle(.plain)
        .onHover { hovered = $0 }
        .animation(.easeOut(duration: 0.14), value: hovered)
    }
}

// MARK: - 2. Frameless Floating "Draw" (画图) Drawer with In-Place Sub-Sections

struct MacArtDrawDrawer: View {
    enum Section: Equatable {
        case main
        case form
        case cast
        case style
        case lens
        case rules
    }

    enum DrawKind: String {
        case single
        case story
    }

    @Bindable var store: YinqiStore
    let song: Song
    let works: [SongArtImage]
    let inheritedStyle: (key: String, label: String)?
    let initialSection: Section
    var expandQueueOnAppear: Bool = false
    var escapeStepToken: Int = 0
    let onOpenRulesDone: (() -> Void)?
    let onDismiss: () -> Void

    @State private var section: Section = .main
    @State private var drawKind: DrawKind = .single
    @State private var targetSong: Song
    @State private var draftNotes: [String: String] = [:]
    @State private var draftRevision: Int = 0
    @State private var drawCount = 1
    @State private var batchMode: SongArtBatchMode = .diff
    @State private var variationSubject = "" // "" | "character" | "scenery"

    // Story controls
    @State private var storyMode: SongArtNarrativeMode = .auto
    @State private var storyCount: Int = 6

    // Form (13 art forms) state
    @State private var onceForm: SongArtFormSelection? = nil
    @State private var pendingForm = SongArtFormSelection(artForm: "classic", formRotation: .default)
    @State private var formMoreExpanded = false
    @State private var savingForm = false

    // Style state
    @State private var hoveredStyleKey: String? = nil

    // Cast & per-song Reference Deck state (isolated from playing song!)
    @State private var castSearch = ""
    @State private var expandedTeamKey: String? = nil
    @State private var castTrial: [SongArtLineupRole] = []
    @State private var castTrialLocked = Set<String>()
    @State private var castTrialSize = 2
    @State private var deckExpanded = false
    @State private var deckQuery = ""
    @State private var localDeck: SongArtDeckResponse? = nil
    @State private var deckSearchResults: [SongArtDeckCandidate]? = nil
    @State private var deckSearchToken = 0
    @State private var deckPastedDataURL: String = ""
    @State private var deckPickedIDs = Set<Int>()
    @State private var deckPickedURLs = Set<String>()
    @State private var deckSearching = false
    @State private var deckSaving = false

    // Look / Lens preset state
    @State private var lookTab = "全部" // 全部 | 穿搭 | 镜头 | 其他
    @State private var selectedLookPresetID = "preset_auto"
    @State private var lookDraftParams = SongArtVisualPresetParams.allAuto
    @State private var lookNoteDraft = ""
    @State private var lookPresetName = ""
    @State private var lookNaming = false
    @State private var lookSaving = false

    // Queue strip state
    @State private var queueExpanded = false
    @State private var submittingCount = 0

    @FocusState private var noteFocused: Bool
    @FocusState private var lookNoteFocused: Bool

    init(
        store: YinqiStore,
        song: Song,
        works: [SongArtImage],
        inheritedStyle: (key: String, label: String)?,
        initialSection: Section,
        initialExpandedTeamKey: String? = nil,
        expandQueueOnAppear: Bool = false,
        escapeStepToken: Int = 0,
        onOpenRulesDone: (() -> Void)?,
        onDismiss: @escaping () -> Void
    ) {
        self.store = store
        self.song = song
        self.works = works
        self.inheritedStyle = inheritedStyle
        self.initialSection = initialSection
        self.expandQueueOnAppear = expandQueueOnAppear
        self.escapeStepToken = escapeStepToken
        self.onOpenRulesDone = onOpenRulesDone
        self.onDismiss = onDismiss
        _section = State(initialValue: initialSection)
        _expandedTeamKey = State(initialValue: initialExpandedTeamKey)
        _targetSong = State(initialValue: song)
        _queueExpanded = State(initialValue: expandQueueOnAppear)
    }

    private var currentDraftKey: String {
        "\(targetSong.id)|\(drawKind.rawValue)"
    }

    private var noteBinding: Binding<String> {
        Binding(
            get: { draftNotes[currentDraftKey] ?? "" },
            set: { newValue in
                draftNotes[currentDraftKey] = newValue
                draftRevision &+= 1
            }
        )
    }

    private var currentNote: String {
        draftNotes[currentDraftKey] ?? ""
    }

    private var hasUnsavedDraft: Bool {
        !currentNote.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty || section != .main || onceForm != nil
    }

    private var settings: SongArtSettingsResponse {
        store.songArtSettings ?? SongArtSettingsResponse()
    }

    private var styleCatalog: [SongArtStyleChoice] {
        settings.styleCatalog.isEmpty ? SongArtStyleFamily.allDefaultCatalog : settings.styleCatalog
    }

    private var quickFavoriteStyles: [SongArtStyleChoice] {
        SongArtStyleFamily.quickStyleChoices(favoriteStyles: settings.favoriteStyles, catalog: styleCatalog, limit: 3)
    }

    private var castCatalog: SongArtCastCatalog {
        if let c = settings.castCatalog, !c.allUnits.isEmpty { return c }
        return .fallbackDemo
    }

    private var savedForm: SongArtFormSelection {
        SongArtFormSelection.from(settings: store.songArtSettings)
    }

    private var activeForm: SongArtFormSelection {
        onceForm ?? savedForm
    }

    private var queueItems: [SongArtQueueItem] {
        store.queueItems(forSongID: targetSong.id)
    }

    private var totalQueuedImages: Int {
        queueItems.reduce(0) { $0 + max(1, $1.count) }
    }

    private var scopedRecentError: String? {
        store.recentArtError(forSongID: targetSong.id)
    }

    private var effectiveDeck: SongArtDeckResponse? {
        if let localDeck, localDeck.songId == targetSong.id { return localDeck }
        if let global = store.currentSongArtDeck, global.songId == targetSong.id { return global }
        return localDeck
    }

    private var styleLabelSummary: String {
        switch settings.style {
        case "preset":
            return SongArtStyleFamily.label(forKey: settings.styleFixed, in: styleCatalog)
        case "rotate", "limited":
            return settings.stylePool.isEmpty || settings.stylePool.count >= styleCatalog.count
                ? "随心轮换"
                : "轮换 · \(settings.stylePool.count) 款"
        default:
            return "智能配歌"
        }
    }

    private var castSummary: String {
        let base = castCatalog.summaryText(subject: settings.subject, cast: settings.cast, count: settings.count)
        if let deck = effectiveDeck?.active, deck.isLocked {
            return "\(base) · \(deck.summaryLabel)"
        }
        return base
    }

    private var defaultOutfitChip: SongArtOutfitChip {
        SongArtOutfitChip(rawValue: settings.defaultOutfit) ?? .original
    }

    private var lookSummary: String {
        if inheritedStyle != nil {
            let catalog = store.songArtVisualPresets?.catalog ?? SongArtVisualPresetsResponse.defaultCatalog
            let s = SongArtVisualPresetsResponse.summaryFor(params: lookDraftParams, catalog: catalog)
            let noteClean = lookNoteDraft.trimmingCharacters(in: .whitespacesAndNewlines)
            if s == "默认自动" || s.isEmpty {
                return noteClean.isEmpty ? "按歌挑" : noteClean
            }
            return noteClean.isEmpty ? s : "\(s) · \(noteClean)"
        }
        var parts: [String] = []
        let s = store.songArtVisualPresets?.summary ?? ""
        if !s.isEmpty && s != "默认自动" {
            parts.append(s)
        }
        if defaultOutfitChip != .original {
            parts.append("默认\(defaultOutfitChip.shortLabel)")
        }
        return parts.isEmpty ? "按歌挑" : parts.joined(separator: " · ")
    }

    private var settingsSyncKey: String {
        "\(settings.drawCount)|\(settings.defaultOutfit)|\(settings.storyMode)|\(settings.storyScenes)|\(settings.artForm)|\(settings.formRotation.enabled)|\(settings.formRotation.pool.joined(separator: ","))"
    }

    private func syncLookDraftFromStore(forceNote: Bool = false) {
        guard inheritedStyle == nil, let presets = store.songArtVisualPresets else { return }
        selectedLookPresetID = presets.state.activeId
        lookDraftParams = presets.effectiveParams
        if forceNote || !lookNoteFocused {
            lookNoteDraft = presets.effectiveNote
        }
    }

    private func syncSettingsFromStore() {
        guard let s = store.songArtSettings else { return }
        drawCount = max(1, min(9, s.drawCount))
        storyMode = SongArtNarrativeMode(rawValue: s.storyMode) ?? .auto
        storyCount = [4, 6].contains(s.storyScenes) ? s.storyScenes : 6
        if onceForm == nil {
            pendingForm = SongArtFormSelection.from(settings: s)
        }
    }

    var body: some View {
        VStack(alignment: .leading, spacing: 0) {
            switch section {
            case .main:
                mainDrawView
            case .form:
                formSubView
            case .cast:
                castSubView
            case .style:
                styleSubView
            case .lens:
                lensSubView
            case .rules:
                MacArtRulesDrawer(
                    store: store,
                    onOpenPresets: inheritedStyle == nil ? {
                        Task {
                            await store.loadSongArtSettingsIfNeeded(force: true)
                            await store.loadSongArtVisualPresets(force: true)
                        }
                        section = .lens
                    } : nil
                ) {
                    if let onOpenRulesDone {
                        onOpenRulesDone()
                    } else {
                        section = .main
                    }
                }
            }
        }
        .padding(.horizontal, 4)
        .frame(width: (section == .cast || section == .lens) ? 520 : 468)
        .onAppear {
            section = initialSection
            syncSettingsFromStore()
            pendingForm = activeForm
            if expandQueueOnAppear { queueExpanded = true }
            syncLookDraftFromStore()
        }
        .onChange(of: store.songArtVisualPresets) { _, _ in
            syncLookDraftFromStore()
        }
        .onChange(of: settingsSyncKey) { _, _ in
            syncSettingsFromStore()
        }
        .onChange(of: expandQueueOnAppear) { _, expand in
            if expand { queueExpanded = true }
        }
        .onChange(of: song.id) { _, _ in
            // 切歌时如果用户没有正在编辑的草稿或子页，自动跟随新歌；若正在创作则锁定原曲并显示一键切换提示
            if !hasUnsavedDraft {
                targetSong = song
                deckSearchResults = nil
                deckPastedDataURL = ""
                deckPickedIDs = []
                deckPickedURLs = []
            }
        }
        .onChange(of: escapeStepToken) { _, _ in
            if section != .main {
                if initialSection == .rules && section == .rules {
                    if let onOpenRulesDone { onOpenRulesDone() } else { onDismiss() }
                } else {
                    section = .main
                }
            } else if noteFocused {
                noteFocused = false
            } else {
                onDismiss()
            }
        }
        .task {
            async let sTask: Void = store.loadSongArtSettingsIfNeeded(force: true)
            async let pTask: Void = store.loadSongArtVisualPresets(force: true)
            _ = await (sTask, pTask)
            syncSettingsFromStore()
            syncLookDraftFromStore()
            pendingForm = activeForm
            if let fetchedDeck = await store.fetchSongArtDeckSnapshot(for: targetSong) {
                localDeck = fetchedDeck
            }
        }
    }

    // MARK: Main Frameless Draw View

    private var mainDrawView: some View {
        VStack(alignment: .leading, spacing: 12) {
            // Header: 画曲绘 + 单张|连续故事 + Close
            HStack(spacing: 14) {
                Text(inheritedStyle != nil ? "沿用画风" : "画曲绘")
                    .font(.system(size: 20, weight: .semibold))
                    .foregroundStyle(MacArtFloatTokens.ink)

                if inheritedStyle == nil {
                    HStack(spacing: 4) {
                        MacArtFloatTextButton(title: "单张", selected: drawKind == .single, fontSize: 13) {
                            drawKind = .single
                        }
                        MacArtFloatTextButton(title: "连续故事", selected: drawKind == .story, fontSize: 13) {
                            drawKind = .story
                        }
                    }
                }

                Spacer()

                Button(action: onDismiss) {
                    Image(systemName: "xmark")
                        .font(.system(size: 14, weight: .semibold))
                        .foregroundStyle(MacArtFloatTokens.ink.opacity(0.76))
                        .frame(width: 28, height: 28)
                        .contentShape(Rectangle())
                }
                .buttonStyle(.plain)
                .help("收起画图 (Esc)")
            }

            // Style-inheritance variation banner
            if let inherited = inheritedStyle {
                VStack(alignment: .leading, spacing: 6) {
                    Text("沿用画风：\(inherited.label)。将新画 1 张，不复制原图角色。")
                        .font(.system(size: 12, weight: .medium))
                        .foregroundStyle(MacArtFloatTokens.warmAmberInk.opacity(0.92))
                        .shadow(color: .black.opacity(0.75), radius: 3, y: 1)

                    HStack(spacing: 4) {
                        ForEach([("", "当前选角"), ("character", "原作角色"), ("scenery", "只画风景")], id: \.0) { item in
                            MacArtFloatTextButton(title: item.1, selected: variationSubject == item.0, fontSize: 12) {
                                variationSubject = item.0
                            }
                        }
                    }
                }
            }

            // Story options (inline when 连续故事)
            if drawKind == .story && inheritedStyle == nil {
                VStack(alignment: .leading, spacing: 6) {
                    HStack(spacing: 8) {
                        Text("形态")
                            .font(.system(size: 11.5, weight: .medium))
                            .foregroundStyle(MacArtFloatTokens.ink.opacity(0.54))
                            .frame(width: 40, alignment: .leading)
                        HStack(spacing: 2) {
                            ForEach(SongArtNarrativeMode.allCases) { m in
                                MacArtFloatTextButton(title: m.label, selected: storyMode == m, fontSize: 12) {
                                    storyMode = m
                                    storyCount = m == .comic4 ? 4 : 6
                                    Task { _ = await store.updateSongArtSettings(storyMode: m.rawValue, storyScenes: storyCount) }
                                }
                            }
                        }
                    }
                    HStack(spacing: 8) {
                        Text("幕数")
                            .font(.system(size: 11.5, weight: .medium))
                            .foregroundStyle(MacArtFloatTokens.ink.opacity(0.54))
                            .frame(width: 40, alignment: .leading)
                        HStack(spacing: 4) {
                            ForEach([4, 6], id: \.self) { cnt in
                                MacArtFloatTextButton(title: "\(cnt) 幕", selected: storyCount == cnt, fontSize: 12) {
                                    storyCount = cnt
                                    Task { _ = await store.updateSongArtSettings(storyScenes: cnt) }
                                }
                            }
                        }
                    }
                }
            }

            // Song-change continuity banner (if track changed while drafting)
            if targetSong.id != song.id {
                HStack(spacing: 8) {
                    Text("正在为《\(targetSong.title)》创作")
                        .font(.system(size: 11.5, weight: .medium))
                        .foregroundStyle(MacArtFloatTokens.warmAmberInk)
                        .lineLimit(1)
                    Spacer()
                    MacArtFloatTextButton(title: "切到《\(song.title)》", prominent: true, fontSize: 11.5) {
                        targetSong = song
                        deckSearchResults = nil
                        deckPastedDataURL = ""
                        deckPickedIDs = []
                        deckPickedURLs = []
                        Task {
                            if let fetched = await store.fetchSongArtDeckSnapshot(for: song) {
                                localDeck = fetched
                            }
                        }
                    }
                }
                .padding(.horizontal, 10)
                .padding(.vertical, 5)
                .background(MacArtFloatTokens.warmAmber.opacity(0.16), in: RoundedRectangle(cornerRadius: 8, style: .continuous))
            }

            // Frameless underline prompt input
            TextField(
                drawKind == .story ? "故事方向或分叉想法（可空）" : "画面想法（可空）",
                text: noteBinding
            )
            .textFieldStyle(.plain)
            .font(.system(size: 14, weight: .regular))
            .foregroundStyle(MacArtFloatTokens.ink)
            .focused($noteFocused)
            .padding(.vertical, 8)
            .overlay(alignment: .bottom) {
                Rectangle()
                    .fill(MacArtFloatTokens.ink.opacity(noteFocused ? 0.56 : 0.24))
                    .frame(height: 1)
            }
            .onSubmit { submitDraw() }

            // 4 Drill-Down Option Rows (模式 / 角色 / 画风 + 快捷常画 / 造型)
            VStack(spacing: 2) {
                if drawKind == .single && inheritedStyle == nil {
                    drillRow(label: "模式", value: activeForm.displayLabel + (onceForm != nil ? " · 本次" : "")) {
                        pendingForm = activeForm
                        formMoreExpanded = false
                        section = .form
                    }
                }
                if inheritedStyle == nil {
                    drillRow(label: "角色", value: castSummary) {
                        castSearch = ""
                        expandedTeamKey = nil
                        Task {
                            await store.loadSongArtLineups()
                            if let fetched = await store.fetchSongArtDeckSnapshot(for: targetSong) {
                                localDeck = fetched
                            }
                        }
                        section = .cast
                    }
                    drillRow(label: "画风", value: styleLabelSummary) {
                        hoveredStyleKey = nil
                        section = .style
                    }

                    // 1-click Quick Style Strip (智能配歌 / 轮换 / 常画前 3 款) — matches Hakoniwa's rapid switching
                    HStack(spacing: 3) {
                        MacArtFloatTextButton(title: "智能配歌", selected: settings.style == "auto", muted: settings.style != "auto", fontSize: 11.5) {
                            Task { _ = await store.updateSongArtSettings(style: "auto") }
                        }
                        MacArtFloatTextButton(
                            title: "轮换",
                            selected: settings.style == "rotate" || settings.style == "limited",
                            muted: !(settings.style == "rotate" || settings.style == "limited"),
                            fontSize: 11.5
                        ) {
                            Task { _ = await store.updateSongArtSettings(style: "rotate") }
                        }
                        ForEach(quickFavoriteStyles) { choice in
                            let on = settings.style == "preset" && settings.styleFixed == choice.key
                            MacArtFloatTextButton(title: choice.label, selected: on, muted: !on, fontSize: 11.5) {
                                Task { _ = await store.updateSongArtSettings(style: "preset", styleFixed: choice.key) }
                            }
                        }
                        Spacer(minLength: 0)
                    }
                    .padding(.leading, 54)
                    .padding(.bottom, 4)
                }
                drillRow(label: "造型与预设", value: lookSummary) {
                    Task {
                        async let sTask: Void = store.loadSongArtSettingsIfNeeded(force: true)
                        async let pTask: Void = store.loadSongArtVisualPresets(force: true)
                        _ = await (sTask, pTask)
                        syncSettingsFromStore()
                        syncLookDraftFromStore()
                    }
                    section = .lens
                }
            }

            // First-draw rules shortcut when song has 0 works
            if works.isEmpty && inheritedStyle == nil {
                HStack {
                    MacArtFloatTextButton(title: "默认规则与美学 DNA", systemImage: "slider.horizontal.3", muted: true, fontSize: 12) {
                        section = .rules
                    }
                    Spacer()
                }
            }

            // Live non-blocking queue strip (per-song scoped)
            if !queueItems.isEmpty || (scopedRecentError?.isEmpty == false) {
                queueStrip
            }

            // Mode flip when count > 1
            if drawKind == .single && inheritedStyle == nil && drawCount > 1 {
                HStack {
                    MacArtFloatTextButton(
                        title: batchMode == .diff ? "不同脑洞（点切同画面）" : "同画面抽卡（点切不同脑洞）",
                        muted: true,
                        fontSize: 11.5
                    ) {
                        batchMode = (batchMode == .diff) ? .same : .diff
                    }
                    Spacer()
                }
            }

            // Footer: 1 / 2 / 3 / 4 / 6 / 9 counts (parity with iOS [1,2,3,4,6] + Mac 9) + Primary solid CTA
            HStack(spacing: 8) {
                if drawKind == .single && inheritedStyle == nil {
                    HStack(spacing: 1) {
                        ForEach([1, 2, 3, 4, 6, 9], id: \.self) { n in
                            Button {
                                drawCount = n
                                Task { _ = await store.updateSongArtSettings(drawCount: n) }
                            } label: {
                                Text("\(n)")
                                    .font(.system(size: 12.5, weight: drawCount == n ? .bold : .medium).monospacedDigit())
                                    .foregroundStyle(drawCount == n ? MacArtFloatTokens.ink : MacArtFloatTokens.ink.opacity(0.60))
                                    .frame(width: 26, height: 28)
                                    .background(
                                        drawCount == n ? MacArtFloatTokens.ink.opacity(0.18) : Color.clear,
                                        in: Circle()
                                    )
                                    .contentShape(Circle())
                            }
                            .buttonStyle(.plain)
                            .help("一次画 \(n) 张")
                        }
                    }
                } else if inheritedStyle != nil {
                    MacArtFloatTextButton(title: "取消草稿", muted: true, fontSize: 12.5) {
                        onDismiss()
                    }
                }

                Spacer()

                MacArtSolidCTA(
                    title: ctaTitle,
                    systemImage: drawKind == .story ? "film.stack" : "pencil",
                    disabled: submittingCount > 0
                ) {
                    submitDraw()
                }
            }
            .padding(.top, 2)
        }
        .padding(.horizontal, 10)
        .padding(.vertical, 8)
    }

    private var ctaTitle: String {
        if submittingCount > 0 {
            return drawKind == .story ? "构思中…" : "提交 \(submittingCount) 张…"
        }
        if drawKind == .story { return "创作故事" }
        if inheritedStyle != nil { return "按此画风画 1 张" }
        return "画 \(drawCount) 张"
    }

    private func drillRow(label: String, value: String, action: @escaping () -> Void) -> some View {
        MacArtDrillRowButton(label: label, value: value, action: action)
    }

    private var queueStrip: some View {
        VStack(alignment: .leading, spacing: 4) {
            if !queueItems.isEmpty {
                Button {
                    withAnimation(.easeOut(duration: 0.16)) { queueExpanded.toggle() }
                } label: {
                    HStack(spacing: 6) {
                        ProgressView()
                            .controlSize(.mini)
                            .scaleEffect(0.78)
                        Text("正在画 \(queueItems.count) 批（共 \(totalQueuedImages) 张）· \(queueExpanded ? "收起" : "查看队列")")
                            .font(.system(size: 12, weight: .semibold).monospacedDigit())
                            .foregroundStyle(MacArtFloatTokens.warmAmberInk)
                        Spacer()
                    }
                    .padding(.horizontal, 10)
                    .padding(.vertical, 6)
                    .background(MacArtFloatTokens.warmAmber.opacity(0.14), in: RoundedRectangle(cornerRadius: 9, style: .continuous))
                    .contentShape(Rectangle())
                }
                .buttonStyle(.plain)

                if queueExpanded {
                    ScrollView {
                        VStack(alignment: .leading, spacing: 4) {
                            ForEach(queueItems) { item in
                                HStack(spacing: 8) {
                                    Text(item.label.isEmpty ? "曲绘任务" : item.label)
                                        .font(.system(size: 12, weight: .medium))
                                        .foregroundStyle(MacArtFloatTokens.ink.opacity(0.90))
                                        .lineLimit(1)
                                    Text(item.stateLabel)
                                        .font(.system(size: 11))
                                        .foregroundStyle(MacArtFloatTokens.ink.opacity(0.56))
                                    Spacer()
                                    MacArtFloatTextButton(title: "取消", muted: true, fontSize: 11) {
                                        Task { _ = await store.cancelSongArtQueueItem(item) }
                                    }
                                }
                            }
                        }
                    }
                    .frame(maxHeight: 110)
                }
            }

            if let err = scopedRecentError, !err.isEmpty {
                HStack(spacing: 6) {
                    Image(systemName: "exclamationmark.triangle.fill")
                        .font(.system(size: 11))
                        .foregroundStyle(MacArtFloatTokens.softRose)
                    Text(err)
                        .font(.system(size: 11.5, weight: .medium))
                        .foregroundStyle(MacArtFloatTokens.softRoseInk)
                        .lineLimit(2)
                }
                .padding(.horizontal, 10)
                .padding(.vertical, 5)
                .background(MacArtFloatTokens.softRose.opacity(0.18), in: RoundedRectangle(cornerRadius: 8, style: .continuous))
                .shadow(color: .black.opacity(0.65), radius: 3, y: 1)
            }
        }
    }

    private func submitDraw() {
        guard submittingCount == 0 else { return }
        let drawTargetSong = targetSong
        let submittedKey = currentDraftKey
        let submittedRev = draftRevision
        let trimmedNote = currentNote.trimmingCharacters(in: .whitespacesAndNewlines)

        if drawKind == .story && inheritedStyle == nil {
            submittingCount = 1
            let activeStyle = settings.style == "preset" ? settings.styleFixed : ""
            let pool = (settings.style == "rotate" || settings.style == "limited") ? settings.stylePool : nil
            Task {
                let created = await store.createSongArtStory(
                    for: drawTargetSong,
                    narrativeMode: storyMode,
                    sceneCount: storyCount,
                    styleKey: activeStyle,
                    stylePool: pool,
                    subject: settings.subject,
                    cast: settings.cast,
                    note: trimmedNote,
                    orientation: .landscape
                )
                submittingCount = 0
                if created != nil && draftRevision == submittedRev {
                    draftNotes[submittedKey] = ""
                }
            }
            return
        }

        let targetCount = inheritedStyle != nil ? 1 : drawCount
        submittingCount = targetCount

        let resolvedStyleMode: String
        let resolvedStyleKey: String
        let resolvedSubject: String
        if let inherited = inheritedStyle {
            resolvedStyleMode = "preset"
            resolvedStyleKey = inherited.key
            resolvedSubject = variationSubject.isEmpty ? settings.subject : variationSubject
        } else {
            resolvedStyleMode = settings.style
            resolvedStyleKey = settings.styleFixed
            resolvedSubject = settings.subject
        }

        let formToUse = activeForm
        let submittedOnceForm = onceForm
        let lookSnap: [String: Any]? = {
            guard inheritedStyle != nil else { return nil }
            var snap: [String: Any] = ["params": lookDraftParams.toPayload()]
            let cleanLookNote = lookNoteDraft.trimmingCharacters(in: .whitespacesAndNewlines)
            if !cleanLookNote.isEmpty { snap["note"] = cleanLookNote }
            return snap
        }()

        Task {
            let ok = await store.submitCreatorDraw(
                for: drawTargetSong,
                mode: targetCount >= 3 ? .triple : .single,
                batchMode: batchMode,
                styleMode: resolvedStyleMode,
                styleKey: resolvedStyleKey,
                stylePool: settings.stylePool,
                subject: resolvedSubject,
                note: trimmedNote,
                preset: .desktop3x2,
                countOverride: targetCount,
                artForm: formToUse.artForm,
                formRotation: formToUse.formRotation,
                lookSnapshot: lookSnap
            )
            submittingCount = 0
            if ok {
                queueExpanded = true
                if draftRevision == submittedRev {
                    draftNotes[submittedKey] = ""
                }
                if onceForm == submittedOnceForm {
                    onceForm = nil
                }
                if inheritedStyle != nil {
                    onDismiss()
                }
            }
        }
    }

    // MARK: Sub-Section A — 模式 (13 Art Forms: 随歌 / 轮换 / 指定)

    private var formSubView: some View {
        let strategy = pendingForm.strategy
        let isDefault = pendingForm == savedForm
        let emptyRotation = pendingForm.formRotation.enabled && pendingForm.formRotation.pool.isEmpty

        return VStack(alignment: .leading, spacing: 10) {
            sectionHeader(title: "曲绘模式") {
                MacArtFloatTextButton(
                    title: savingForm ? "保存中…" : (isDefault ? "已设为常用" : "设为常用"),
                    prominent: !isDefault,
                    disabled: emptyRotation || isDefault || savingForm
                ) {
                    savingForm = true
                    let target = pendingForm
                    Task {
                        let ok = await store.updateSongArtSettings(
                            artForm: target.artForm,
                            formRotation: target.formRotation,
                            toastMessage: "已设为常用模式"
                        )
                        savingForm = false
                        if ok { onceForm = nil }
                    }
                }
            }

            // 3 strategy tabs: 随歌 / 轮换 / 指定
            HStack(spacing: 6) {
                ForEach(SongArtFormSelection.Strategy.allCases) { st in
                    MacArtFloatTextButton(title: st.label, selected: strategy == st, fontSize: 13) {
                        switch st {
                        case .interpret:
                            pendingForm.artForm = "interpret"
                            pendingForm.formRotation.enabled = false
                        case .rotate:
                            if pendingForm.formRotation.pool.isEmpty {
                                pendingForm.formRotation.pool = SongArtFormRotation.default.pool
                            }
                            pendingForm.formRotation.enabled = true
                        case .fixed:
                            pendingForm.formRotation.enabled = false
                            if pendingForm.artForm == "interpret" {
                                pendingForm.artForm = "classic"
                            }
                        }
                    }
                }
            }

            Text(
                strategy == .interpret
                    ? "跟着词曲选取最动人的一瞬。多张时变化动作、机位和景别。"
                    : strategy == .fixed
                        ? "每张沿用同一种画法，构图随歌变化。"
                        : emptyRotation
                            ? "至少选一种画法，或返回放弃修改。"
                            : "勾选参与轮换，点星设为常画，其余偶尔画。"
            )
            .font(.system(size: 11.5))
            .foregroundStyle(MacArtFloatTokens.ink.opacity(0.62))
            .shadow(color: .black.opacity(0.72), radius: 2, y: 1)

            if strategy != .interpret {
                let visibleOptions: [SongArtFormOption] = {
                    if strategy == .rotate && !formMoreExpanded {
                        return SongArtFormOption.catalog.enumerated().compactMap { idx, opt in
                            (idx < 4 || pendingForm.formRotation.pool.contains(opt.key)) ? opt : nil
                        }
                    }
                    return SongArtFormOption.catalog
                }()

                ScrollView {
                    VStack(spacing: 4) {
                        ForEach(visibleOptions) { opt in
                            formOptionRow(opt, rotating: strategy == .rotate)
                        }

                        if strategy == .rotate && visibleOptions.count < SongArtFormOption.catalog.count {
                            HStack {
                                MacArtFloatTextButton(title: "更多画法 ▾", muted: true, fontSize: 12) {
                                    formMoreExpanded = true
                                }
                                Spacer()
                            }
                            .padding(.top, 2)
                        }
                    }
                }
                .frame(maxHeight: 360)
            }

            sectionFooter(
                summary: "常用 · \(savedForm.displayLabel)",
                confirmTitle: isDefault ? "确定" : "仅本次",
                disabled: emptyRotation || savingForm
            ) {
                onceForm = isDefault ? nil : pendingForm
                section = .main
            }
        }
        .padding(.horizontal, 10)
        .padding(.vertical, 8)
    }

    private func formOptionRow(_ opt: SongArtFormOption, rotating: Bool) -> some View {
        let selected = rotating
            ? pendingForm.formRotation.pool.contains(opt.key)
            : pendingForm.artForm == opt.key
        let starred = pendingForm.formRotation.stars.contains(opt.key)

        return HStack(spacing: 10) {
            Button {
                if rotating {
                    if let idx = pendingForm.formRotation.pool.firstIndex(of: opt.key) {
                        pendingForm.formRotation.pool.remove(at: idx)
                        pendingForm.formRotation.stars.removeAll { $0 == opt.key }
                    } else {
                        pendingForm.formRotation.pool.append(opt.key)
                    }
                } else {
                    pendingForm.artForm = opt.key
                }
            } label: {
                HStack(spacing: 10) {
                    MacArtFormSwatch(formKey: opt.key, selected: selected)
                    VStack(alignment: .leading, spacing: 2) {
                        Text(opt.title)
                            .font(.system(size: 13, weight: selected ? .bold : .medium))
                            .foregroundStyle(selected ? MacArtFloatTokens.ink : MacArtFloatTokens.ink.opacity(0.84))
                        Text(opt.subtitle)
                            .font(.system(size: 11))
                            .foregroundStyle(MacArtFloatTokens.ink.opacity(0.56))
                            .lineLimit(1)
                    }
                    Spacer()
                    if selected {
                        Image(systemName: "checkmark")
                            .font(.system(size: 11.5, weight: .bold))
                            .foregroundStyle(MacArtFloatTokens.warmAmber)
                    }
                }
                .padding(.horizontal, 8)
                .padding(.vertical, 6)
                .background(
                    selected ? MacArtFloatTokens.ink.opacity(0.12) : Color.clear,
                    in: RoundedRectangle(cornerRadius: 8, style: .continuous)
                )
                .contentShape(Rectangle())
            }
            .buttonStyle(.plain)

            if rotating {
                Button {
                    if !pendingForm.formRotation.pool.contains(opt.key) {
                        pendingForm.formRotation.pool.append(opt.key)
                    }
                    if let idx = pendingForm.formRotation.stars.firstIndex(of: opt.key) {
                        pendingForm.formRotation.stars.remove(at: idx)
                    } else {
                        pendingForm.formRotation.stars.append(opt.key)
                    }
                } label: {
                    Text(starred ? "★" : "☆")
                        .font(.system(size: 14))
                        .foregroundStyle(starred ? MacArtFloatTokens.warmAmber : MacArtFloatTokens.ink.opacity(0.45))
                        .frame(width: 26, height: 26)
                        .contentShape(Rectangle())
                }
                .buttonStyle(.plain)
                .help(starred ? "取消常画" : "设为常画")
            }
        }
    }

    // MARK: Sub-Section B — 画风 (13 Curated Styles × 4 Families + Zero-Cost Preview)

    private var styleSubView: some View {
        let isRot = settings.style == "rotate" || settings.style == "limited"
        let poolSet = Set(settings.stylePool.isEmpty ? styleCatalog.map(\.key) : settings.stylePool)
        let previewArt: SongArtImage? = {
            let key = hoveredStyleKey ?? (settings.style == "preset" ? settings.styleFixed : nil)
            guard let key else { return nil }
            return works.first(where: { $0.styleKey == key })
        }()

        return VStack(alignment: .leading, spacing: 10) {
            sectionHeader(title: "画风") { EmptyView() }

            // Quick mode strip: 智能配歌 / 随心轮换
            HStack(spacing: 6) {
                MacArtFloatTextButton(title: "智能配歌", selected: settings.style == "auto", fontSize: 13) {
                    Task { _ = await store.updateSongArtSettings(style: "auto") }
                }
                MacArtFloatTextButton(title: "随心轮换", selected: isRot, fontSize: 13) {
                    let pool = settings.stylePool.isEmpty ? styleCatalog.map(\.key) : settings.stylePool
                    Task { _ = await store.updateSongArtSettings(style: "rotate", stylePool: pool) }
                }
            }

            if isRot {
                Text("轮换模式下点击画风勾选/取消参与池（点选只决定下一张怎么画）")
                    .font(.system(size: 11))
                    .foregroundStyle(MacArtFloatTokens.ink.opacity(0.56))
            }

            ScrollView {
                VStack(alignment: .leading, spacing: 10) {
                    ForEach(SongArtStyleFamily.grouped(from: styleCatalog), id: \.family.id) { group in
                        HStack(alignment: .top, spacing: 8) {
                            Text(group.family.title)
                                .font(.system(size: 11, weight: .medium))
                                .foregroundStyle(MacArtFloatTokens.ink.opacity(0.52))
                                .frame(width: 62, alignment: .leading)
                                .padding(.top, 5)

                            MacWrapChipLayout(horizontalSpacing: 4, verticalSpacing: 4) {
                                ForEach(group.styles) { choice in
                                    let selected = isRot
                                        ? poolSet.contains(choice.key)
                                        : (settings.style == "preset" && settings.styleFixed == choice.key)
                                    MacArtFloatTextButton(
                                        title: choice.label,
                                        selected: selected,
                                        muted: isRot && !selected,
                                        fontSize: 12.5
                                    ) {
                                        if isRot {
                                            var next = poolSet
                                            if next.contains(choice.key) {
                                                if next.count > 1 { next.remove(choice.key) }
                                            } else {
                                                next.insert(choice.key)
                                            }
                                            let ordered = styleCatalog.map(\.key).filter { next.contains($0) }
                                            let nextStyle = ordered.count < styleCatalog.count ? "limited" : "rotate"
                                            Task { _ = await store.updateSongArtSettings(style: nextStyle, stylePool: ordered) }
                                        } else {
                                            Task { _ = await store.updateSongArtSettings(style: "preset", styleFixed: choice.key) }
                                        }
                                    }
                                    .onHover { over in
                                        if over { hoveredStyleKey = choice.key }
                                        else if hoveredStyleKey == choice.key { hoveredStyleKey = nil }
                                    }
                                }
                            }
                        }
                    }
                }
            }
            .frame(maxHeight: 340)

            VStack(spacing: 0) {
                Rectangle()
                    .fill(MacArtFloatTokens.ink.opacity(0.14))
                    .frame(height: 0.5)
                    .padding(.bottom, 10)
                HStack(spacing: 10) {
                    if let art = previewArt,
                       let url = MacArtExportHelper.resolvedURL(store: store, path: art.thumbUrl ?? art.url) {
                        LazyImage(url: url) { state in
                            if let img = state.image {
                                img.resizable().scaledToFill()
                            }
                        }
                        .pipeline(store.library.imagePipeline)
                        .frame(width: 64, height: 40)
                        .clipShape(.rect(cornerRadius: 6, style: .continuous))
                        .overlay(RoundedRectangle(cornerRadius: 6).strokeBorder(MacArtFloatTokens.ink.opacity(0.28), lineWidth: 0.7))
                    }

                    Text(styleLabelSummary)
                        .font(.system(size: 12))
                        .foregroundStyle(MacArtFloatTokens.ink.opacity(0.72))
                        .lineLimit(1)
                    Spacer()
                    MacArtSolidCTA(title: "确定", compact: true) {
                        section = .main
                    }
                }
            }
            .padding(.top, 2)
        }
        .padding(.horizontal, 10)
        .padding(.vertical, 8)
    }

    // MARK: Sub-Section C — 角色 (Hakoniwa 2-Column Cast Wall + Unified Team Pills + Trial Crossover + Lineups + Reference Deck)

    private var castSubView: some View {
        let currentCast = settings.cast ?? [:]
        let currentSubject = settings.subject
        let multiTeam = currentCast.keys.count > 1
        let castLabelWidth: CGFloat = 76
        let query = castSearch.trimmingCharacters(in: .whitespacesAndNewlines).lowercased()

        let selectedMembers: [(team: String, name: String)] = currentCast.keys.sorted().flatMap { team in
            ((currentCast[team] ?? nil) ?? []).map { (team: team, name: $0) }
        }
        let searchRoleHits: [(team: String, unitLabel: String, name: String)] = {
            guard !query.isEmpty else { return [] }
            var hits: [(team: String, unitLabel: String, name: String)] = []
            for unit in castCatalog.allUnits {
                for m in unit.members {
                    if m.name.lowercased().contains(query) || m.aliases.contains(where: { $0.lowercased().contains(query) }) {
                        hits.append((team: unit.key, unitLabel: unit.label, name: m.name))
                    }
                }
            }
            return Array(hits.prefix(16))
        }()
        let filteredGroups: [SongArtCastGroup] = {
            guard !query.isEmpty else { return castCatalog.groups }
            return castCatalog.groups.compactMap { g in
                let hits = g.units.filter { u in
                    u.label.lowercased().contains(query)
                        || u.key.lowercased().contains(query)
                        || u.aliases.contains(where: { $0.lowercased().contains(query) })
                        || u.members.contains(where: { $0.name.lowercased().contains(query) || $0.aliases.contains(where: { $0.lowercased().contains(query) }) })
                }
                return hits.isEmpty ? nil : SongArtCastGroup(label: g.label, units: hits)
            }
        }()

        return VStack(alignment: .leading, spacing: 10) {
            sectionHeader(title: "画谁") {
                MacArtFloatTextButton(title: "清空", muted: true, fontSize: 12, disabled: currentSubject == "song" && currentCast.isEmpty) {
                    castTrial = []
                    castTrialLocked = []
                    expandedTeamKey = nil
                    Task { _ = await store.updateSongArtSettings(subject: "song", cast: [:]) }
                }
            }

            // Subject modes (frameless floating typography — zero gray bordered bubbles)
            HStack(spacing: 4) {
                ForEach([("song", "按歌自由"), ("character", "原作角色"), ("scenery", "纯风景"), ("mix", "角色混搭")], id: \.0) { item in
                    let isModeActive = currentSubject == item.0
                    Button {
                        if item.0 == "mix" {
                            let nextSub = (currentSubject == "mix" && !currentCast.isEmpty) ? "cast" : "mix"
                            Task { _ = await store.updateSongArtSettings(subject: nextSub, cast: currentCast) }
                        } else {
                            Task { _ = await store.updateSongArtSettings(subject: item.0, cast: [:]) }
                        }
                    } label: {
                        Text(item.1)
                            .font(.system(size: 12.5, weight: isModeActive ? .bold : .medium))
                            .foregroundStyle(isModeActive ? MacArtFloatTokens.warmAmberInk : MacArtFloatTokens.ink.opacity(0.68))
                            .padding(.horizontal, 10)
                            .padding(.vertical, 5)
                            .background(
                                isModeActive ? MacArtFloatTokens.warmAmber.opacity(0.20) : Color.clear,
                                in: Capsule()
                            )
                            .contentShape(Capsule())
                    }
                    .buttonStyle(.plain)
                }
                Spacer(minLength: 0)
            }

            // Minimalist Hakoniwa hairline search + 试搭一组
            HStack(spacing: 10) {
                HStack(spacing: 6) {
                    Image(systemName: "magnifyingglass")
                        .font(.system(size: 11.5))
                        .foregroundStyle(MacArtFloatTokens.ink.opacity(0.45))
                    TextField("搜团或角色", text: $castSearch)
                        .textFieldStyle(.plain)
                        .font(.system(size: 13))
                        .foregroundStyle(MacArtFloatTokens.ink)
                    if !castSearch.isEmpty {
                        Button {
                            castSearch = ""
                        } label: {
                            Image(systemName: "xmark.circle.fill")
                                .font(.system(size: 12))
                                .foregroundStyle(MacArtFloatTokens.ink.opacity(0.48))
                        }
                        .buttonStyle(.plain)
                    }
                }
                .padding(.vertical, 5)
                .overlay(alignment: .bottom) {
                    Rectangle()
                        .fill(MacArtFloatTokens.ink.opacity(0.26))
                        .frame(height: 1)
                }

                MacArtFloatTextButton(
                    title: "试搭一组",
                    systemImage: "dice",
                    selected: !castTrial.isEmpty,
                    prominent: !castTrial.isEmpty,
                    fontSize: 12.5
                ) {
                    rollCastTrial(size: castTrialSize)
                }
            }

            ScrollView {
                VStack(alignment: .leading, spacing: 11) {
                    // Trial crossover builder
                    if !castTrial.isEmpty {
                        VStack(alignment: .leading, spacing: 7) {
                            HStack(spacing: 6) {
                                Text("点名字钉住，再试搭只换没钉的")
                                    .font(.system(size: 11))
                                    .foregroundStyle(MacArtFloatTokens.ink.opacity(0.60))
                                Spacer()
                                ForEach([2, 3, 4], id: \.self) { n in
                                    MacArtFloatTextButton(title: "\(n)人", selected: castTrialSize == n, fontSize: 11) {
                                        castTrialSize = n
                                        rollCastTrial(size: n)
                                    }
                                }
                            }
                            MacWrapChipLayout(horizontalSpacing: 6, verticalSpacing: 6) {
                                ForEach(castTrial) { role in
                                    let locked = castTrialLocked.contains(role.id)
                                    MacArtFloatTextButton(
                                        title: locked ? "📌 \(role.name)" : role.name,
                                        selected: locked,
                                        fontSize: 12
                                    ) {
                                        if locked { castTrialLocked.remove(role.id) }
                                        else { castTrialLocked.insert(role.id) }
                                    }
                                }
                                MacArtFloatTextButton(title: "收藏这组", prominent: true, fontSize: 11.5) {
                                    Task { _ = await store.saveSongArtLineup(operation: "add", roles: castTrial) }
                                }
                                MacArtFloatTextButton(title: "取消", muted: true, fontSize: 11.5) {
                                    castTrial = []
                                    castTrialLocked = []
                                }
                            }
                        }
                        .padding(10)
                        .background(MacArtFloatTokens.ink.opacity(0.06), in: RoundedRectangle(cornerRadius: 11, style: .continuous))
                        .overlay(
                            RoundedRectangle(cornerRadius: 11, style: .continuous)
                                .strokeBorder(MacArtFloatTokens.ink.opacity(0.10), lineWidth: 0.6)
                        )
                    }

                    // Synced saved lineups shelf (2-column aligned)
                    if !store.songArtLineups.isEmpty {
                        HStack(alignment: .top, spacing: 0) {
                            Text("收藏阵容")
                                .font(.system(size: 11.5, weight: .medium))
                                .foregroundStyle(MacArtFloatTokens.ink.opacity(0.52))
                                .frame(width: castLabelWidth, alignment: .leading)
                                .padding(.top, 5)
                            MacWrapChipLayout(horizontalSpacing: 6, verticalSpacing: 5) {
                                ForEach(store.songArtLineups.prefix(8)) { lineup in
                                    HStack(spacing: 0) {
                                        Button {
                                            castTrial = lineup.roles
                                            castTrialLocked = []
                                            castTrialSize = min(4, max(2, lineup.roles.count))
                                        } label: {
                                            Text(lineup.displayLabel)
                                                .font(.system(size: 11.5, weight: .medium))
                                                .foregroundStyle(MacArtFloatTokens.ink.opacity(0.86))
                                                .padding(.leading, 10)
                                                .padding(.trailing, 5)
                                                .padding(.vertical, 4)
                                        }
                                        .buttonStyle(.plain)

                                        Button {
                                            Task { _ = await store.saveSongArtLineup(operation: "remove", roles: lineup.roles) }
                                        } label: {
                                            Image(systemName: "xmark")
                                                .font(.system(size: 8.5, weight: .semibold))
                                                .foregroundStyle(MacArtFloatTokens.ink.opacity(0.42))
                                                .frame(width: 20, height: 22)
                                        }
                                        .buttonStyle(.plain)
                                        .help("移除此收藏阵容")
                                    }
                                    .background(MacArtFloatTokens.ink.opacity(0.07), in: Capsule())
                                }
                            }
                        }
                    }

                    // 我的推 (Favorites, 2-column aligned)
                    if !settings.favorites.isEmpty {
                        HStack(alignment: .top, spacing: 0) {
                            Text("我的推")
                                .font(.system(size: 11.5, weight: .medium))
                                .foregroundStyle(MacArtFloatTokens.ink.opacity(0.52))
                                .frame(width: castLabelWidth, alignment: .leading)
                                .padding(.top, 5)
                            MacWrapChipLayout(horizontalSpacing: 6, verticalSpacing: 5) {
                                ForEach(settings.favorites, id: \.self) { favName in
                                    if let team = castCatalog.allUnits.first(where: { $0.members.contains(where: { $0.name == favName }) }) {
                                        let picked = isMemberPicked(team: team.key, name: favName, in: currentCast)
                                        MacArtCastMemberPill(
                                            name: favName,
                                            picked: picked,
                                            isFavorite: true,
                                            onTogglePick: { toggleMember(team: team.key, name: favName) },
                                            onToggleFavorite: { toggleFavoriteRole(favName) }
                                        )
                                    }
                                }
                            }
                        }
                    }

                    // Collapsible Character Reference Deck (indented to match right column)
                    if ["song", "character", "nijika_cast"].contains(currentSubject) {
                        characterDeckSection
                            .padding(.leading, castLabelWidth)
                    }

                    // Direct individual role hits when searching
                    if !searchRoleHits.isEmpty {
                        HStack(alignment: .top, spacing: 0) {
                            Text("匹配角色")
                                .font(.system(size: 11.5, weight: .medium))
                                .foregroundStyle(MacArtFloatTokens.warmAmber.opacity(0.86))
                                .frame(width: castLabelWidth, alignment: .leading)
                                .padding(.top, 6)
                            MacWrapChipLayout(horizontalSpacing: 6, verticalSpacing: 6) {
                                ForEach(searchRoleHits, id: \.name) { hit in
                                    let picked = isMemberPicked(team: hit.team, name: hit.name, in: currentCast)
                                    let fav = settings.favorites.contains(hit.name)
                                    MacArtCastMemberPill(
                                        name: hit.name,
                                        picked: picked,
                                        isFavorite: fav,
                                        onTogglePick: { toggleMember(team: hit.team, name: hit.name) },
                                        onToggleFavorite: { toggleFavoriteRole(hit.name) }
                                    )
                                }
                            }
                        }
                    }

                    // Work / Unit 2-column wall (faithful Hakoniwa .spm-cast-row)
                    if filteredGroups.isEmpty {
                        Text("没有找到匹配的作品或角色")
                            .font(.system(size: 12))
                            .foregroundStyle(MacArtFloatTokens.ink.opacity(0.52))
                            .padding(.leading, castLabelWidth)
                            .padding(.vertical, 8)
                    } else {
                        ForEach(filteredGroups) { group in
                            VStack(alignment: .leading, spacing: 7) {
                                HStack(alignment: .top, spacing: 0) {
                                    Text(group.label)
                                        .font(.system(size: 11.5, weight: .medium))
                                        .foregroundStyle(MacArtFloatTokens.ink.opacity(0.52))
                                        .lineLimit(2)
                                        .frame(width: castLabelWidth, alignment: .leading)
                                        .padding(.top, 6)

                                    MacWrapChipLayout(horizontalSpacing: 6, verticalSpacing: 6) {
                                        ForEach(group.units) { unit in
                                            let on = currentCast.keys.contains(unit.key)
                                            let pickedList = (currentCast[unit.key] ?? nil) ?? []
                                            let badge = on && !pickedList.isEmpty ? "\(pickedList.count)人" : nil
                                            MacArtCastTeamPill(
                                                title: unit.label,
                                                badge: badge,
                                                selected: on,
                                                expanded: expandedTeamKey == unit.key,
                                                hasMembers: !unit.members.isEmpty,
                                                onToggleSelect: { toggleUnit(unit.key) },
                                                onToggleExpand: {
                                                    withAnimation(.easeOut(duration: 0.16)) {
                                                        expandedTeamKey = (expandedTeamKey == unit.key) ? nil : unit.key
                                                    }
                                                }
                                            )
                                        }
                                    }
                                }

                                // In-place expanded member & subunit tray (indented cleanly under right column)
                                if let expandedKey = expandedTeamKey,
                                   let unit = group.units.first(where: { $0.key == expandedKey }) {
                                    VStack(alignment: .leading, spacing: 7) {
                                        if !unit.subunits.isEmpty {
                                            MacWrapChipLayout(horizontalSpacing: 5, verticalSpacing: 5) {
                                                ForEach(unit.subunits) { sub in
                                                    let currentList = (currentCast[unit.key] ?? nil) ?? []
                                                    let subActive = !sub.members.isEmpty
                                                        && currentList.count == sub.members.count
                                                        && sub.members.allSatisfy { currentList.contains($0) }
                                                    Button {
                                                        toggleSubunit(team: unit.key, members: sub.members)
                                                    } label: {
                                                        Text(sub.label)
                                                            .font(.system(size: 11, weight: subActive ? .semibold : .medium))
                                                            .foregroundStyle(subActive ? MacArtFloatTokens.warmAmberInk : MacArtFloatTokens.ink.opacity(0.68))
                                                            .padding(.horizontal, 9)
                                                            .padding(.vertical, 3.5)
                                                            .background(
                                                                subActive ? MacArtFloatTokens.warmAmber.opacity(0.20) : MacArtFloatTokens.ink.opacity(0.06),
                                                                in: Capsule()
                                                            )
                                                    }
                                                    .buttonStyle(.plain)
                                                }
                                            }
                                        }
                                        MacWrapChipLayout(horizontalSpacing: 6, verticalSpacing: 6) {
                                            ForEach(unit.members) { m in
                                                let picked = isMemberPicked(team: unit.key, name: m.name, in: currentCast)
                                                let fav = settings.favorites.contains(m.name)
                                                MacArtCastMemberPill(
                                                    name: m.name,
                                                    picked: picked,
                                                    isFavorite: fav,
                                                    onTogglePick: { toggleMember(team: unit.key, name: m.name) },
                                                    onToggleFavorite: { toggleFavoriteRole(m.name) }
                                                )
                                            }
                                        }
                                    }
                                    .padding(.horizontal, 8)
                                    .padding(.vertical, 6)
                                    .frame(maxWidth: .infinity, alignment: .leading)
                                    .background(MacArtFloatTokens.ink.opacity(0.045), in: RoundedRectangle(cornerRadius: 10, style: .continuous))
                                    .padding(.leading, castLabelWidth)
                                    .transition(.opacity)
                                }
                            }
                        }
                    }
                }
                .padding(.trailing, 4)
            }
            .frame(maxHeight: 336)

            // 画几个人 (frameless Hakoniwa row aligned to 76pt grid)
            HStack(spacing: 0) {
                Text("人数")
                    .font(.system(size: 12, weight: .medium))
                    .foregroundStyle(MacArtFloatTokens.ink.opacity(0.52))
                    .frame(width: castLabelWidth, alignment: .leading)
                HStack(spacing: 4) {
                    ForEach(SongArtCastCountMode.allCases) { cm in
                        let on = (settings.count ?? "auto") == cm.rawValue
                        Button {
                            Task { _ = await store.updateSongArtSettings(count: cm.rawValue) }
                        } label: {
                            Text(cm.label)
                                .font(.system(size: 12, weight: on ? .bold : .medium))
                                .foregroundStyle(on ? MacArtFloatTokens.warmAmberInk : MacArtFloatTokens.ink.opacity(0.66))
                                .padding(.horizontal, 9)
                                .padding(.vertical, 4.5)
                                .background(
                                    on ? MacArtFloatTokens.warmAmber.opacity(0.20) : Color.clear,
                                    in: Capsule()
                                )
                                .contentShape(Capsule())
                        }
                        .buttonStyle(.plain)
                    }
                }
                Spacer(minLength: 0)
            }

            // Selected individual removable chips
            if !selectedMembers.isEmpty {
                MacWrapChipLayout(horizontalSpacing: 5, verticalSpacing: 5) {
                    ForEach(selectedMembers.prefix(10), id: \.name) { pair in
                        Button {
                            toggleMember(team: pair.team, name: pair.name)
                        } label: {
                            HStack(spacing: 4) {
                                Text(pair.name)
                                Image(systemName: "xmark")
                                    .font(.system(size: 8.5, weight: .bold))
                            }
                            .font(.system(size: 11.5, weight: .medium))
                            .foregroundStyle(MacArtFloatTokens.warmAmberInk)
                            .padding(.horizontal, 9)
                            .padding(.vertical, 3.5)
                            .background(MacArtFloatTokens.warmAmber.opacity(0.20), in: Capsule())
                        }
                        .buttonStyle(.plain)
                    }
                }
                .padding(.leading, castLabelWidth)
            }

            // Footer with crisp 0.5pt hairline divider
            VStack(spacing: 0) {
                Rectangle()
                    .fill(MacArtFloatTokens.ink.opacity(0.14))
                    .frame(height: 0.5)
                    .padding(.bottom, 10)
                HStack(spacing: 8) {
                    Text(castSummary)
                        .font(.system(size: 12))
                        .foregroundStyle(MacArtFloatTokens.ink.opacity(0.74))
                        .lineLimit(1)
                    Spacer()
                    if multiTeam {
                        MacArtFloatTextButton(
                            title: currentSubject == "mix" ? "改轮着画" : "改混搭同框",
                            fontSize: 12
                        ) {
                            let nextSub = currentSubject == "mix" ? "cast" : "mix"
                            Task { _ = await store.updateSongArtSettings(subject: nextSub, cast: currentCast) }
                        }
                    }
                    if castTrial.count >= 2 {
                        MacArtSolidCTA(title: "用这组", compact: true) {
                            var dict: [String: [String]?] = [:]
                            for role in castTrial {
                                var list = (dict[role.team] ?? nil) ?? []
                                if !list.contains(role.name) { list.append(role.name) }
                                dict[role.team] = list
                            }
                            let sub = dict.keys.count > 1 ? "mix" : "cast"
                            castTrial = []
                            castTrialLocked = []
                            Task { _ = await store.updateSongArtSettings(subject: sub, cast: dict, count: "all") }
                            section = .main
                        }
                    } else {
                        MacArtSolidCTA(title: "确定", compact: true) {
                            section = .main
                        }
                    }
                }
            }
            .padding(.top, 2)
        }
        .padding(.horizontal, 10)
        .padding(.vertical, 8)
    }

    private func toggleFavoriteRole(_ name: String) {
        var nextFavs = settings.favorites
        if let idx = nextFavs.firstIndex(of: name) { nextFavs.remove(at: idx) }
        else { nextFavs.append(name) }
        Task { _ = await store.updateSongArtSettings(favorites: nextFavs) }
    }

    private var characterDeckSection: some View {
        let deck = effectiveDeck
        let active = deck?.active
        let candidates = deckSearchResults ?? deck?.candidates ?? []

        return VStack(alignment: .leading, spacing: 6) {
            Button {
                deckExpanded.toggle()
                if deckExpanded {
                    if deckQuery.isEmpty { deckQuery = active?.characterName ?? "" }
                    let loadSong = targetSong
                    Task {
                        if let fetched = await store.fetchSongArtDeckSnapshot(for: loadSong), targetSong.id == loadSong.id {
                            localDeck = fetched
                        }
                    }
                }
            } label: {
                HStack(spacing: 6) {
                    Image(systemName: deckExpanded ? "chevron.down" : "chevron.right")
                        .font(.system(size: 10, weight: .semibold))
                    Text("角色参考立绘")
                        .font(.system(size: 11.5, weight: .medium))
                    if let active, active.isLocked {
                        Text("· \(active.summaryLabel)")
                            .font(.system(size: 11))
                            .foregroundStyle(MacArtFloatTokens.warmAmber)
                    }
                    Spacer()
                }
                .foregroundStyle(MacArtFloatTokens.ink.opacity(0.66))
                .contentShape(Rectangle())
            }
            .buttonStyle(.plain)

            if deckExpanded {
                HStack(spacing: 6) {
                    TextField("角色名（搜公开立绘）", text: $deckQuery)
                        .textFieldStyle(.plain)
                        .font(.system(size: 12))
                        .foregroundStyle(MacArtFloatTokens.ink)
                        .padding(.vertical, 4)
                        .overlay(alignment: .bottom) {
                            Rectangle().fill(MacArtFloatTokens.ink.opacity(0.22)).frame(height: 1)
                        }
                        .onSubmit { runDeckSearch() }
                    MacArtFloatTextButton(title: deckSearching ? "搜…" : "搜立绘", systemImage: "magnifyingglass", fontSize: 11.5, disabled: deckSearching) {
                        runDeckSearch()
                    }
                    MacArtFloatTextButton(
                        title: deckPastedDataURL.isEmpty ? "贴图" : "已贴图",
                        systemImage: "doc.on.clipboard",
                        selected: !deckPastedDataURL.isEmpty,
                        fontSize: 11.5
                    ) {
                        pasteDeckImageFromClipboard()
                    }
                    .help("从剪贴板粘贴参考图作为角色立绘")
                }

                if !candidates.isEmpty {
                    ScrollView(.horizontal, showsIndicators: false) {
                        HStack(spacing: 6) {
                            ForEach(candidates.prefix(12)) { cand in
                                let picked = (cand.imageId != nil && deckPickedIDs.contains(cand.imageId!))
                                    || (!cand.sourceUrl.isEmpty && deckPickedURLs.contains(cand.sourceUrl))
                                let url = MacArtExportHelper.resolvedURL(store: store, path: cand.thumbUrl.isEmpty ? cand.url : cand.thumbUrl)
                                Button {
                                    if let iid = cand.imageId {
                                        if deckPickedIDs.contains(iid) { deckPickedIDs.remove(iid) }
                                        else { deckPickedIDs.insert(iid) }
                                    } else if !cand.sourceUrl.isEmpty {
                                        if deckPickedURLs.contains(cand.sourceUrl) { deckPickedURLs.remove(cand.sourceUrl) }
                                        else { deckPickedURLs.insert(cand.sourceUrl) }
                                    }
                                    if deckQuery.isEmpty, !cand.label.isEmpty { deckQuery = cand.label }
                                } label: {
                                    ZStack {
                                        Color.white.opacity(0.08)
                                        if let url {
                                            LazyImage(url: url) { state in
                                                if let img = state.image { img.resizable().scaledToFill() }
                                            }
                                            .pipeline(store.library.imagePipeline)
                                        }
                                    }
                                    .frame(width: 56, height: 74)
                                    .clipShape(.rect(cornerRadius: 6, style: .continuous))
                                    .overlay(
                                        RoundedRectangle(cornerRadius: 6)
                                            .strokeBorder(picked ? MacArtFloatTokens.warmAmber : MacArtFloatTokens.ink.opacity(0.18), lineWidth: picked ? 2 : 0.7)
                                    )
                                }
                                .buttonStyle(.plain)
                                .help(cand.label)
                            }
                        }
                    }
                } else if deckSearchResults != nil && !deckSearching {
                    Text("未搜到匹配立绘，可换关键词或点「贴图」粘贴剪贴板图片")
                        .font(.system(size: 11))
                        .foregroundStyle(MacArtFloatTokens.ink.opacity(0.56))
                }

                HStack(spacing: 6) {
                    MacArtFloatTextButton(title: "锁给本曲", systemImage: "lock", prominent: true, fontSize: 11.5, disabled: deckSaving) {
                        commitDeck(scope: "song")
                    }
                    MacArtFloatTextButton(title: "记住歌手", fontSize: 11.5, disabled: deckSaving) {
                        commitDeck(scope: "artist")
                    }
                    if active?.isLocked == true {
                        MacArtFloatTextButton(title: "恢复自动", muted: true, fontSize: 11.5, disabled: deckSaving) {
                            commitDeck(scope: "clear", clearArtist: active?.scope == "artist")
                        }
                    }
                }
            }
        }
    }

    private func runDeckSearch() {
        let q = deckQuery.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !q.isEmpty, !deckSearching else { return }
        deckSearching = true
        deckSearchToken &+= 1
        let token = deckSearchToken
        let searchSong = targetSong
        Task {
            let results = await store.searchSongArtDeck(for: searchSong, query: q)
            guard deckSearchToken == token, targetSong.id == searchSong.id else { return }
            deckSearchResults = results
            deckSearching = false
        }
    }

    private func pasteDeckImageFromClipboard() {
        let pb = NSPasteboard.general
        var nsImage: NSImage?
        if let img = pb.readObjects(forClasses: [NSImage.self], options: nil)?.first as? NSImage {
            nsImage = img
        } else if let data = pb.data(forType: .png) ?? pb.data(forType: .tiff) {
            nsImage = NSImage(data: data)
        }
        guard let nsImage,
              let tiff = nsImage.tiffRepresentation,
              let rep = NSBitmapImageRep(data: tiff),
              let png = rep.representation(using: .png, properties: [:]) else {
            store.showToast("剪贴板里没有可用图片")
            return
        }
        deckPastedDataURL = "data:image/png;base64,\(png.base64EncodedString())"
        store.showToast("已贴入剪贴板参考图，点「锁给本曲」生效")
    }

    private func commitDeck(scope: String, clearArtist: Bool = false) {
        deckSaving = true
        let saveSong = targetSong
        let ids = Array(deckPickedIDs)
        let urls = Array(deckPickedURLs)
        let pasted = deckPastedDataURL
        let name = deckQuery.trimmingCharacters(in: .whitespacesAndNewlines)
        Task {
            let ok = await store.saveSongArtDeck(
                for: saveSong,
                scope: scope,
                characterName: name,
                imageIDs: ids,
                imageURLs: urls,
                dataURL: pasted,
                clearArtist: clearArtist
            )
            deckSaving = false
            if ok {
                deckPickedIDs = []
                deckPickedURLs = []
                deckPastedDataURL = ""
                if let refreshed = await store.fetchSongArtDeckSnapshot(for: saveSong), targetSong.id == saveSong.id {
                    localDeck = refreshed
                }
            }
        }
    }

    private func isMemberPicked(team: String, name: String, in cast: [String: [String]?]) -> Bool {
        SongArtCastCatalog.isMemberPicked(team: team, name: name, in: cast)
    }

    private func toggleUnit(_ teamKey: String) {
        let res = SongArtCastCatalog.toggleUnit(
            teamKey,
            in: settings.cast ?? [:],
            currentSubject: settings.subject
        )
        Task { _ = await store.updateSongArtSettings(subject: res.subject, cast: res.cast) }
    }

    private func toggleMember(team: String, name: String) {
        let allMembers = castCatalog.allUnits.first(where: { $0.key == team })?.members.map(\.name) ?? []
        let res = SongArtCastCatalog.toggleMember(
            team: team,
            name: name,
            allMembers: allMembers,
            in: settings.cast ?? [:],
            currentSubject: settings.subject
        )
        Task { _ = await store.updateSongArtSettings(subject: res.subject, cast: res.cast) }
    }

    private func toggleSubunit(team: String, members: [String]) {
        let res = SongArtCastCatalog.toggleSubunit(
            team: team,
            members: members,
            in: settings.cast ?? [:],
            currentSubject: settings.subject
        )
        Task { _ = await store.updateSongArtSettings(subject: res.subject, cast: res.cast) }
    }

    private func rollCastTrial(size: Int) {
        let locked = castTrial.filter { castTrialLocked.contains($0.id) }
        let lockedTeams = Set(locked.map(\.team))
        let poolUnits = castCatalog.allUnits.filter { !$0.members.isEmpty && !lockedTeams.contains($0.key) }.shuffled()
        var picked = locked
        for unit in poolUnits where picked.count < size {
            if let member = unit.members.randomElement() {
                picked.append(SongArtLineupRole(team: unit.key, name: member.name))
            }
        }
        castTrial = picked
    }

    // MARK: Sub-Section D — 造型与画面预设 (Full iOS/Web/Backend Parity: All Catalog Dimensions + ref_mode + default_outfit)

    private static let wearDimensionKeys = ["outfit", "socks", "shoes"]
    private static let shotDimensionKeys = ["framing", "angle", "focus"]

    private func otherDimensionKeys(in catalog: [SongArtVisualPresetDimension]) -> [String] {
        let grouped = Set(Self.wearDimensionKeys + Self.shotDimensionKeys)
        let extras = catalog.map(\.key).filter { !grouped.contains($0) }
        return extras.isEmpty ? ["proportion", "ref_mode"] : extras
    }

    private func nonAutoCount(forKeys keys: [String], includeDefaultOutfit: Bool = false, includeNote: Bool = false) -> Int {
        var count = keys.filter { lookDraftParams.value(for: $0) != "auto" }.count
        if includeDefaultOutfit && inheritedStyle == nil && defaultOutfitChip != .original {
            count += 1
        }
        if includeNote && !lookNoteDraft.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty {
            count += 1
        }
        return count
    }

    private var lensSubView: some View {
        let presets = store.songArtVisualPresets ?? SongArtVisualPresetsResponse()
        let allPresets = presets.builtins + presets.state.custom
        let isLocalDraft = inheritedStyle != nil
        let hasCustomOutfit = !isLocalDraft && defaultOutfitChip != .original
        let isDefault = isLocalDraft
            ? (lookDraftParams.isAllAuto && lookNoteDraft.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty)
            : (presets.state.activeId == "preset_auto"
               && lookDraftParams.isAllAuto
               && lookNoteDraft.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty
               && !hasCustomOutfit)
        let otherKeys = otherDimensionKeys(in: presets.catalog)
        let wearCount = nonAutoCount(forKeys: Self.wearDimensionKeys, includeDefaultOutfit: true)
        let shotCount = nonAutoCount(forKeys: Self.shotDimensionKeys)
        let otherCount = nonAutoCount(forKeys: otherKeys, includeNote: true)
        let basedOnPreset: SongArtVisualPresetItem? = {
            guard !isLocalDraft, !presets.state.basedOn.isEmpty else { return nil }
            return presets.state.custom.first(where: { $0.id == presets.state.basedOn })
        }()

        return VStack(alignment: .leading, spacing: 10) {
            sectionHeader(title: isLocalDraft ? "本次造型" : "画面参数与预设") {
                MacArtFloatTextButton(title: "恢复默认", muted: true, fontSize: 12, disabled: isDefault || lookSaving) {
                    selectedLookPresetID = "preset_auto"
                    lookDraftParams = .allAuto
                    lookNoteDraft = ""
                    if !isLocalDraft {
                        Task {
                            _ = await store.selectSongArtVisualPreset(presetID: "preset_auto")
                            if defaultOutfitChip != .original {
                                _ = await store.updateSongArtSettings(defaultOutfit: SongArtOutfitChip.original.rawValue)
                            }
                        }
                    }
                }
            }

            // Filter tabs: default「全部」exposes every preset + all 8+ dimensions immediately (parity with iOS SongArtPresetSheet)
            HStack(spacing: 6) {
                lookTabButton(title: "全部", badgeCount: 0)
                lookTabButton(title: "穿搭", badgeCount: wearCount)
                lookTabButton(title: "镜头", badgeCount: shotCount)
                lookTabButton(title: "其他", badgeCount: otherCount)
                Spacer(minLength: 0)
            }

            ScrollView {
                VStack(alignment: .leading, spacing: 14) {
                    // 1. Builtin & Custom Presets Shelf (always visible in「全部」)
                    if lookTab == "全部" {
                        VStack(alignment: .leading, spacing: 7) {
                            Text("我的预设（iPhone / Mac / Web 同步）")
                                .font(.system(size: 11, weight: .semibold))
                                .foregroundStyle(MacArtFloatTokens.ink.opacity(0.56))

                            MacWrapChipLayout(horizontalSpacing: 6, verticalSpacing: 6) {
                                ForEach(allPresets) { item in
                                    let active = isLocalDraft
                                        ? (lookDraftParams == item.params)
                                        : (selectedLookPresetID == item.id && lookDraftParams == item.params)
                                    HStack(spacing: 2) {
                                        Button {
                                            selectedLookPresetID = item.id
                                            lookDraftParams = item.params
                                            lookNoteDraft = ""
                                            if !isLocalDraft {
                                                Task { _ = await store.selectSongArtVisualPreset(presetID: item.id) }
                                            }
                                        } label: {
                                            Text(item.name)
                                                .font(.system(size: 12.5, weight: active ? .bold : .medium))
                                                .foregroundStyle(active ? MacArtFloatTokens.warmAmberInk : MacArtFloatTokens.ink.opacity(0.82))
                                                .padding(.horizontal, 12)
                                                .padding(.vertical, 5)
                                                .background(
                                                    active ? MacArtFloatTokens.warmAmber.opacity(0.28) : MacArtFloatTokens.ink.opacity(0.09),
                                                    in: Capsule()
                                                )
                                        }
                                        .buttonStyle(.plain)

                                        if !item.builtin && !isLocalDraft {
                                            Button {
                                                Task { _ = await store.deleteCustomSongArtVisualPreset(presetID: item.id) }
                                            } label: {
                                                Image(systemName: "xmark")
                                                    .font(.system(size: 9.5, weight: .semibold))
                                                    .foregroundStyle(MacArtFloatTokens.ink.opacity(0.50))
                                                    .frame(width: 18, height: 18)
                                            }
                                            .buttonStyle(.plain)
                                            .help("删除自定义预设 \(item.name)")
                                        }
                                    }
                                }
                            }
                        }

                        Rectangle()
                            .fill(MacArtFloatTokens.ink.opacity(0.10))
                            .frame(height: 0.5)
                    }

                    // 2. Wear section: all wear catalog dimensions + iOS-shared default_outfit quick selector
                    if lookTab == "全部" || lookTab == "穿搭" {
                        dimensionRows(keys: Self.wearDimensionKeys, catalog: presets.catalog)

                        if !isLocalDraft {
                            HStack(alignment: .top, spacing: 8) {
                                Text("默认服装")
                                    .font(.system(size: 11.5, weight: .medium))
                                    .foregroundStyle(MacArtFloatTokens.ink.opacity(0.52))
                                    .frame(width: 56, alignment: .leading)
                                    .padding(.top, 5)
                                MacWrapChipLayout(horizontalSpacing: 4, verticalSpacing: 4) {
                                    ForEach(SongArtOutfitChip.allCases) { chip in
                                        MacArtFloatTextButton(
                                            title: chip.label,
                                            selected: defaultOutfitChip == chip,
                                            fontSize: 12
                                        ) {
                                            Task {
                                                _ = await store.updateSongArtSettings(
                                                    defaultOutfit: chip.rawValue,
                                                    toastMessage: "默认服装已设为：\(chip.label)"
                                                )
                                            }
                                        }
                                    }
                                }
                            }
                        }
                    }

                    // 3. Shot / Camera section: framing, angle, focus
                    if lookTab == "全部" || lookTab == "镜头" {
                        if lookTab == "全部" {
                            Rectangle()
                                .fill(MacArtFloatTokens.ink.opacity(0.08))
                                .frame(height: 0.5)
                        }
                        dimensionRows(keys: Self.shotDimensionKeys, catalog: presets.catalog)
                    }

                    // 4. Other section: proportion, ref_mode (参考图), any future server catalog dimension, and note
                    if lookTab == "全部" || lookTab == "其他" {
                        if lookTab == "全部" {
                            Rectangle()
                                .fill(MacArtFloatTokens.ink.opacity(0.08))
                                .frame(height: 0.5)
                        }
                        dimensionRows(keys: otherKeys, catalog: presets.catalog)

                        VStack(alignment: .leading, spacing: 4) {
                            Text("造型补充（发型、表情、动作…）")
                                .font(.system(size: 11, weight: .medium))
                                .foregroundStyle(MacArtFloatTokens.ink.opacity(0.52))
                            TextField("例：低马尾、侧头轻笑", text: $lookNoteDraft)
                                .textFieldStyle(.plain)
                                .font(.system(size: 12.5))
                                .foregroundStyle(MacArtFloatTokens.ink)
                                .focused($lookNoteFocused)
                                .padding(.vertical, 5)
                                .overlay(alignment: .bottom) {
                                    Rectangle().fill(MacArtFloatTokens.ink.opacity(0.24)).frame(height: 1)
                                }
                                .onSubmit { commitLookDraft() }
                        }
                    }

                    // 5. Save Custom Preset bar (accessible from every tab)
                    if !isLocalDraft {
                        Rectangle()
                            .fill(MacArtFloatTokens.ink.opacity(0.10))
                            .frame(height: 0.5)

                        if lookNaming {
                            HStack(spacing: 6) {
                                TextField("存为新预设名（如：私服赤足坐姿）", text: $lookPresetName)
                                    .textFieldStyle(.plain)
                                    .font(.system(size: 12.5))
                                    .foregroundStyle(MacArtFloatTokens.ink)
                                    .padding(.vertical, 5)
                                    .overlay(alignment: .bottom) {
                                        Rectangle().fill(MacArtFloatTokens.ink.opacity(0.24)).frame(height: 1)
                                    }
                                    .onSubmit { saveNewLookPreset() }
                                MacArtFloatTextButton(title: "保存", prominent: true, fontSize: 12, disabled: lookSaving) {
                                    saveNewLookPreset()
                                }
                                MacArtFloatTextButton(title: "取消", muted: true, fontSize: 12) {
                                    lookNaming = false
                                }
                            }
                        } else if !lookDraftParams.isAllAuto {
                            HStack(spacing: 10) {
                                if let basedOnPreset, selectedLookPresetID == "custom_draft" {
                                    MacArtFloatTextButton(title: "存回「\(basedOnPreset.name)」", prominent: true, fontSize: 12, disabled: lookSaving) {
                                        lookSaving = true
                                        Task {
                                            _ = await store.saveCustomSongArtVisualPreset(
                                                name: basedOnPreset.name,
                                                params: lookDraftParams,
                                                presetID: basedOnPreset.id
                                            )
                                            lookSaving = false
                                        }
                                    }
                                }
                                MacArtFloatTextButton(title: "+ 存为自定义预设", muted: true, fontSize: 12) {
                                    lookNaming = true
                                }
                            }
                        }
                    }
                }
                .padding(.trailing, 4)
            }
            .frame(maxHeight: 370)

            sectionFooter(
                summary: lookFooterSummary(presets: presets, isLocalDraft: isLocalDraft),
                confirmTitle: "确定",
                disabled: lookSaving
            ) {
                let cleanNote = lookNoteDraft.trimmingCharacters(in: .whitespacesAndNewlines)
                let noteChanged = cleanNote != presets.effectiveNote.trimmingCharacters(in: .whitespacesAndNewlines)
                let paramsChanged = lookDraftParams != presets.effectiveParams
                if !isLocalDraft && (noteChanged || paramsChanged) {
                    commitLookDraft()
                }
                section = .main
            }
        }
        .padding(.horizontal, 10)
        .padding(.vertical, 8)
    }

    private func lookTabButton(title: String, badgeCount: Int) -> some View {
        let selected = lookTab == title
        return Button {
            lookTab = title
        } label: {
            HStack(spacing: 4) {
                Text(title)
                    .font(.system(size: 13, weight: selected ? .bold : .medium))
                if badgeCount > 0 {
                    Text("\(badgeCount)")
                        .font(.system(size: 10, weight: .bold).monospacedDigit())
                        .foregroundStyle(selected ? MacArtFloatTokens.warmAmberInk : MacArtFloatTokens.warmAmber)
                        .padding(.horizontal, 5)
                        .padding(.vertical, 1)
                        .background(MacArtFloatTokens.warmAmber.opacity(selected ? 0.28 : 0.16), in: Capsule())
                }
            }
            .foregroundStyle(selected ? MacArtFloatTokens.warmAmberInk : MacArtFloatTokens.ink.opacity(0.70))
            .padding(.horizontal, 10)
            .padding(.vertical, 4)
            .background(selected ? MacArtFloatTokens.warmAmber.opacity(0.20) : Color.clear, in: Capsule())
            .contentShape(Capsule())
        }
        .buttonStyle(.plain)
    }

    private func lookFooterSummary(presets: SongArtVisualPresetsResponse, isLocalDraft: Bool) -> String {
        let base = SongArtVisualPresetsResponse.summaryFor(params: lookDraftParams, catalog: presets.catalog)
        var parts: [String] = []
        if !base.isEmpty && base != "默认自动" { parts.append(base) }
        if !isLocalDraft && defaultOutfitChip != .original { parts.append("默认\(defaultOutfitChip.shortLabel)") }
        let noteClean = lookNoteDraft.trimmingCharacters(in: .whitespacesAndNewlines)
        if !noteClean.isEmpty { parts.append(noteClean) }
        return parts.isEmpty ? "默认自动" : parts.joined(separator: " · ")
    }

    private func saveNewLookPreset() {
        let name = lookPresetName.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !name.isEmpty, !lookSaving else { return }
        lookSaving = true
        Task {
            let ok = await store.saveCustomSongArtVisualPreset(name: name, params: lookDraftParams)
            lookSaving = false
            if ok {
                lookPresetName = ""
                lookNaming = false
            }
        }
    }

    private func dimensionRows(keys: [String], catalog: [SongArtVisualPresetDimension]) -> some View {
        VStack(alignment: .leading, spacing: 10) {
            ForEach(keys, id: \.self) { dimKey in
                if let dim = catalog.first(where: { $0.key == dimKey }) {
                    HStack(alignment: .top, spacing: 8) {
                        Text(dim.label)
                            .font(.system(size: 11.5, weight: .medium))
                            .foregroundStyle(MacArtFloatTokens.ink.opacity(0.52))
                            .frame(width: 56, alignment: .leading)
                            .padding(.top, 5)
                        MacWrapChipLayout(horizontalSpacing: 4, verticalSpacing: 4) {
                            ForEach(dim.options) { opt in
                                let selected = lookDraftParams.value(for: dim.key) == opt.key
                                MacArtFloatTextButton(title: opt.label, selected: selected, fontSize: 12) {
                                    lookDraftParams.setValue(opt.key, for: dim.key)
                                    let noteClean = lookNoteDraft.trimmingCharacters(in: .whitespacesAndNewlines)
                                    selectedLookPresetID = (lookDraftParams.isAllAuto && noteClean.isEmpty) ? "preset_auto" : "custom_draft"
                                    if inheritedStyle == nil {
                                        commitLookDraft(silent: true)
                                    }
                                }
                            }
                        }
                    }
                }
            }
        }
    }

    private func commitLookDraft(silent: Bool = false) {
        guard inheritedStyle == nil else { return }
        let params = lookDraftParams
        let note = lookNoteDraft.trimmingCharacters(in: .whitespacesAndNewlines)
        Task {
            _ = await store.updateSongArtVisualPresetDraft(params, note: note, toastMessage: silent ? nil : "已应用造型参数")
        }
    }

    // MARK: Shared Sub-Section Header & Footer

    private func sectionHeader<Trailing: View>(title: String, @ViewBuilder trailing: () -> Trailing) -> some View {
        HStack(spacing: 8) {
            Button {
                section = .main
            } label: {
                Image(systemName: "chevron.left")
                    .font(.system(size: 14, weight: .semibold))
                    .foregroundStyle(MacArtFloatTokens.ink.opacity(0.84))
                    .frame(width: 28, height: 28)
                    .contentShape(Rectangle())
            }
            .buttonStyle(.plain)
            .help("返回画图")

            Text(title)
                .font(.system(size: 19, weight: .semibold))
                .foregroundStyle(MacArtFloatTokens.ink)
                .shadow(color: .black.opacity(0.78), radius: 4, y: 1)

            Spacer()

            trailing()
        }
    }

    private func sectionFooter(summary: String, confirmTitle: String, disabled: Bool = false, onConfirm: @escaping () -> Void) -> some View {
        VStack(spacing: 0) {
            Rectangle()
                .fill(MacArtFloatTokens.ink.opacity(0.14))
                .frame(height: 0.5)
                .padding(.bottom, 10)
            HStack(spacing: 8) {
                Text(summary)
                    .font(.system(size: 12))
                    .foregroundStyle(MacArtFloatTokens.ink.opacity(0.72))
                    .lineLimit(1)
                Spacer()
                MacArtSolidCTA(title: confirmTitle, compact: true, disabled: disabled, action: onConfirm)
            }
        }
        .padding(.top, 2)
    }
}

/// Authentic Hakoniwa `.spm-cast-item`: borderless floating typography when unselected,
/// soft pill illumination on hover/selected, compact disclosure chevron tucked cleanly next to the label.
private struct MacArtCastTeamPill: View {
    let title: String
    let badge: String?
    let selected: Bool
    let expanded: Bool
    let hasMembers: Bool
    let onToggleSelect: () -> Void
    let onToggleExpand: () -> Void

    @State private var hovered = false

    var body: some View {
        HStack(spacing: 0) {
            Button(action: onToggleSelect) {
                HStack(spacing: 4) {
                    Text(title)
                        .font(.system(size: 13, weight: selected ? .bold : .medium))
                        .foregroundStyle(selected ? MacArtFloatTokens.warmAmberInk : MacArtFloatTokens.ink.opacity(hovered ? 0.98 : 0.82))
                    if let badge, !badge.isEmpty {
                        Text(badge)
                            .font(.system(size: 11, weight: .semibold))
                            .foregroundStyle(MacArtFloatTokens.warmAmber.opacity(0.92))
                    }
                }
                .padding(.leading, 9)
                .padding(.trailing, hasMembers ? 2 : 9)
                .padding(.vertical, 5)
                .contentShape(Rectangle())
            }
            .buttonStyle(.plain)

            if hasMembers {
                Button(action: onToggleExpand) {
                    Image(systemName: "chevron.right")
                        .font(.system(size: 9.5, weight: .semibold))
                        .foregroundStyle(
                            expanded
                                ? MacArtFloatTokens.ink
                                : (selected ? MacArtFloatTokens.warmAmberInk.opacity(0.84) : MacArtFloatTokens.ink.opacity(hovered ? 0.82 : 0.44))
                        )
                        .rotationEffect(.degrees(expanded ? 90 : 0))
                        .frame(width: 20, height: 24)
                        .contentShape(Rectangle())
                }
                .buttonStyle(.plain)
                .help(expanded ? "收起成员" : "展开成员")
            }
        }
        .background(
            selected
                ? MacArtFloatTokens.warmAmber.opacity(0.20)
                : (expanded ? MacArtFloatTokens.ink.opacity(0.12) : (hovered ? MacArtFloatTokens.ink.opacity(0.09) : Color.clear)),
            in: Capsule()
        )
        .onHover { hovered = $0 }
    }
}

/// Authentic Hakoniwa `.spm-cast-item` for individual members: borderless until hovered or picked!
private struct MacArtCastMemberPill: View {
    let name: String
    let picked: Bool
    let isFavorite: Bool
    let onTogglePick: () -> Void
    let onToggleFavorite: () -> Void

    @State private var hovered = false

    var body: some View {
        HStack(spacing: 0) {
            Button(action: onTogglePick) {
                Text(name)
                    .font(.system(size: 12.5, weight: picked ? .bold : .regular))
                    .foregroundStyle(picked ? MacArtFloatTokens.warmAmberInk : MacArtFloatTokens.ink.opacity(hovered ? 0.98 : 0.80))
                    .padding(.leading, 8)
                    .padding(.trailing, 2)
                    .padding(.vertical, 4)
                    .contentShape(Rectangle())
            }
            .buttonStyle(.plain)

            Button(action: onToggleFavorite) {
                Text(isFavorite ? "♥" : "♡")
                    .font(.system(size: 12))
                    .foregroundStyle(
                        isFavorite
                            ? MacArtFloatTokens.softRose
                            : MacArtFloatTokens.ink.opacity(hovered ? 0.65 : 0.0)
                    )
                    .frame(width: 20, height: 22)
                    .contentShape(Rectangle())
            }
            .buttonStyle(.plain)
            .help(isFavorite ? "从我的推移除" : "加入我的推")
        }
        .background(
            picked
                ? MacArtFloatTokens.warmAmber.opacity(0.20)
                : (hovered ? MacArtFloatTokens.ink.opacity(0.09) : Color.clear),
            in: Capsule()
        )
        .onHover { hovered = $0 }
    }
}

private struct MacArtDrillRowButton: View {
    let label: String
    let value: String
    let action: () -> Void

    @State private var hovered = false

    var body: some View {
        Button(action: action) {
            HStack(spacing: 14) {
                Text(label)
                    .font(.system(size: 13.5, weight: .medium))
                    .foregroundStyle(MacArtFloatTokens.ink.opacity(0.56))
                    .frame(width: 44, alignment: .leading)
                Text(value)
                    .font(.system(size: 15, weight: .semibold))
                    .foregroundStyle(MacArtFloatTokens.ink.opacity(hovered ? 1.0 : 0.94))
                    .lineLimit(1)
                    .frame(maxWidth: .infinity, alignment: .leading)
                Image(systemName: "chevron.right")
                    .font(.system(size: 12, weight: .semibold))
                    .foregroundStyle(MacArtFloatTokens.ink.opacity(hovered ? 0.88 : 0.44))
            }
            .padding(.horizontal, 6)
            .frame(height: 48)
            .background(
                hovered ? MacArtFloatTokens.ink.opacity(0.08) : Color.clear,
                in: RoundedRectangle(cornerRadius: 10, style: .continuous)
            )
            .contentShape(Rectangle())
        }
        .buttonStyle(.plain)
        .onHover { hovered = $0 }
    }
}

/// Faithful SwiftUI port of Hakoniwa's miniature composition swatches (`space-music.css:1671-1682`).
private struct MacArtFormSwatch: View {
    let formKey: String
    let selected: Bool

    private func hex(_ r: Double, _ g: Double, _ b: Double, _ a: Double = 1) -> Color {
        Color(red: r / 255, green: g / 255, blue: b / 255, opacity: a)
    }

    var body: some View {
        ZStack {
            swatchArtwork
        }
        .frame(width: 56, height: 36)
        .clipShape(.rect(cornerRadius: 6, style: .continuous))
        .overlay(
            RoundedRectangle(cornerRadius: 6, style: .continuous)
                .strokeBorder(Color.white.opacity(0.18), lineWidth: 0.75)
        )
        .overlay(
            RoundedRectangle(cornerRadius: 8, style: .continuous)
                .strokeBorder(selected ? MacArtFloatTokens.ink.opacity(0.95) : Color.clear, lineWidth: 1.8)
                .padding(-2.5)
        )
    }

    @ViewBuilder
    private var swatchArtwork: some View {
        switch formKey {
        case "interpret":
            ZStack {
                LinearGradient(colors: [hex(87, 100, 158), hex(232, 161, 160), hex(255, 206, 151)], startPoint: .top, endPoint: .bottom)
                LinearGradient(stops: [.init(color: .clear, location: 0.55), .init(color: hex(48, 71, 107), location: 0.56)], startPoint: .topLeading, endPoint: .bottomTrailing)
                Circle().fill(hex(255, 246, 217)).frame(width: 7, height: 7).offset(x: 10, y: -5)
            }
        case "classic":
            ZStack {
                hex(239, 185, 161)
                Ellipse().fill(hex(142, 84, 100)).frame(width: 24, height: 28).offset(x: 0, y: 2)
                Ellipse().fill(hex(255, 223, 188)).frame(width: 14, height: 15).offset(x: 0, y: -2)
                Ellipse().fill(hex(103, 62, 80)).frame(width: 34, height: 22).offset(x: 0, y: 16)
            }
        case "cinema":
            ZStack {
                LinearGradient(colors: [hex(102, 139, 151), hex(253, 185, 123), hex(94, 84, 97)], startPoint: .topLeading, endPoint: .bottomTrailing)
                HStack(spacing: 0) {
                    hex(25, 37, 52).frame(width: 8)
                    Spacer()
                    hex(39, 40, 56).frame(width: 3).offset(x: -10)
                    Spacer()
                }
                VStack(spacing: 0) {
                    hex(23, 30, 42).frame(height: 5)
                    Spacer()
                    hex(23, 30, 42).frame(height: 5)
                }
            }
        case "time":
            ZStack {
                HStack(spacing: 0) {
                    LinearGradient(colors: [hex(250, 198, 128), hex(232, 134, 108)], startPoint: .top, endPoint: .bottom)
                    LinearGradient(colors: [hex(42, 56, 102), hex(94, 118, 164)], startPoint: .top, endPoint: .bottom)
                }
                Rectangle().fill(Color.white.opacity(0.55)).frame(width: 1)
                Circle().fill(hex(255, 244, 210)).frame(width: 7, height: 7).offset(x: -12, y: -6)
                Circle().fill(hex(216, 228, 255)).frame(width: 6, height: 6).offset(x: 12, y: -7)
            }
        case "shadow":
            ZStack {
                LinearGradient(colors: [hex(255, 216, 148), hex(217, 118, 92), hex(58, 44, 68)], startPoint: .topLeading, endPoint: .bottomTrailing)
                LinearGradient(stops: [.init(color: .clear, location: 0.44), .init(color: hex(18, 16, 28, 0.88), location: 0.46)], startPoint: .topLeading, endPoint: .bottomTrailing)
                Circle().fill(hex(255, 245, 214, 0.92)).frame(width: 9, height: 9).offset(x: -13, y: -7)
            }
        case "place":
            ZStack {
                LinearGradient(colors: [hex(130, 195, 225), hex(249, 243, 205)], startPoint: .top, endPoint: .bottom)
                LinearGradient(stops: [.init(color: hex(95, 150, 152), location: 0.46), .init(color: .clear, location: 0.47)], startPoint: .bottomLeading, endPoint: .topTrailing)
                LinearGradient(stops: [.init(color: .clear, location: 0.56), .init(color: hex(51, 87, 115), location: 0.57)], startPoint: .topLeading, endPoint: .bottomTrailing)
            }
        case "detail":
            ZStack {
                LinearGradient(stops: [.init(color: hex(237, 203, 145), location: 0.68), .init(color: hex(171, 98, 64), location: 0.69)], startPoint: .topLeading, endPoint: .bottomTrailing)
                Circle().fill(hex(188, 133, 105)).frame(width: 24, height: 24).offset(x: -2, y: 2)
                Circle().fill(hex(255, 242, 216)).frame(width: 19, height: 19).offset(x: -2, y: 2)
                Circle().fill(hex(158, 83, 66)).frame(width: 12, height: 12).offset(x: -2, y: 2)
            }
        case "lyric":
            ZStack {
                LinearGradient(colors: [hex(216, 135, 135), hex(255, 217, 162)], startPoint: .top, endPoint: .bottom)
                LinearGradient(stops: [.init(color: hex(57, 61, 99), location: 0.44), .init(color: .clear, location: 0.45)], startPoint: .bottomLeading, endPoint: .topTrailing)
                LinearGradient(stops: [.init(color: .clear, location: 0.52), .init(color: hex(119, 63, 87), location: 0.53), .init(color: hex(119, 63, 87), location: 0.60), .init(color: .clear, location: 0.61)], startPoint: .topLeading, endPoint: .bottomTrailing)
                Circle().fill(hex(255, 227, 161)).frame(width: 9, height: 9).offset(x: 11, y: -6)
            }
        case "metaphor":
            ZStack {
                LinearGradient(stops: [.init(color: hex(128, 84, 130), location: 0.38), .init(color: hex(215, 164, 175), location: 0.39), .init(color: hex(215, 164, 175), location: 0.60), .init(color: hex(70, 80, 120), location: 0.61)], startPoint: .topLeading, endPoint: .bottomTrailing)
                Circle().fill(hex(253, 233, 196)).frame(width: 12, height: 12)
            }
        case "poster":
            ZStack {
                LinearGradient(stops: [.init(color: hex(25, 57, 88), location: 0.27), .init(color: hex(255, 241, 207), location: 0.28), .init(color: hex(255, 241, 207), location: 0.44), .init(color: hex(229, 86, 66), location: 0.45), .init(color: hex(229, 86, 66), location: 0.73), .init(color: hex(25, 57, 88), location: 0.74)], startPoint: .topLeading, endPoint: .bottomTrailing)
                Circle().fill(hex(255, 223, 113)).frame(width: 11, height: 11).offset(x: 9, y: -5)
            }
        case "gesture":
            ZStack {
                hex(252, 244, 226)
                Ellipse().fill(hex(255, 232, 167)).frame(width: 34, height: 20).offset(x: -3, y: 14)
                Rectangle().fill(hex(103, 126, 161)).frame(width: 68, height: 2).rotationEffect(.degrees(46)).offset(y: -3)
                Rectangle().fill(hex(219, 121, 103)).frame(width: 68, height: 2).rotationEffect(.degrees(46)).offset(y: 4)
            }
        case "snapshot":
            ZStack {
                hex(95, 150, 152)
                Circle().fill(hex(194, 103, 85)).frame(width: 28, height: 28).offset(x: 4, y: 3)
                Circle().fill(hex(255, 207, 137)).frame(width: 16, height: 16).offset(x: 4, y: 3)
                HStack {
                    hex(22, 48, 59).frame(width: 12)
                    Spacer()
                    hex(22, 48, 59).frame(width: 6)
                }
            }
        case "mv":
            ZStack {
                LinearGradient(stops: [.init(color: hex(116, 214, 198), location: 0.44), .init(color: hex(255, 234, 114), location: 0.45), .init(color: hex(255, 234, 114), location: 0.60), .init(color: hex(243, 129, 113), location: 0.61)], startPoint: .bottomLeading, endPoint: .topTrailing)
                HStack(spacing: 9) {
                    ForEach(0..<4, id: \.self) { _ in
                        Rectangle().fill(hex(23, 49, 85, 0.72)).frame(width: 4, height: 56).rotationEffect(.degrees(-28))
                    }
                }
            }
        case "rhythm":
            ZStack {
                hex(35, 44, 86)
                Circle().strokeBorder(hex(86, 86, 130), lineWidth: 5).frame(width: 58, height: 58).offset(x: -16, y: 14)
                Circle().strokeBorder(hex(212, 119, 100), lineWidth: 5).frame(width: 42, height: 42).offset(x: -16, y: 14)
                Circle().fill(hex(241, 207, 155)).frame(width: 22, height: 22).offset(x: -16, y: 14)
            }
        default:
            LinearGradient(colors: [hex(87, 100, 158), hex(232, 161, 160)], startPoint: .topLeading, endPoint: .bottomTrailing)
        }
    }
}

// MARK: - 3. Frameless "默认规则 & 美学 DNA" Sub-View

struct MacArtRulesDrawer: View {
    @Bindable var store: YinqiStore
    var onOpenPresets: (() -> Void)? = nil
    let onBack: () -> Void

    @State private var rules = SongArtRulesConfig()
    @State private var dnaSummary = ""
    @State private var dnaNote = ""
    @State private var dnaEnabled = true
    @State private var dnaSaving = false
    @State private var dnaAnalyzing = false

    private var settings: SongArtSettingsResponse {
        store.songArtSettings ?? SongArtSettingsResponse()
    }

    private var currentDefaultOutfit: SongArtOutfitChip {
        SongArtOutfitChip(rawValue: settings.defaultOutfit) ?? .original
    }

    private var currentStoryMode: SongArtNarrativeMode {
        SongArtNarrativeMode(rawValue: settings.storyMode) ?? .auto
    }

    private var autoMode: String {
        if rules.autoAll { return "all" }
        if rules.autoFavorites { return "fav" }
        return "off"
    }

    var body: some View {
        VStack(alignment: .leading, spacing: 12) {
            HStack(spacing: 8) {
                Button(action: onBack) {
                    HStack(spacing: 4) {
                        Image(systemName: "chevron.left")
                            .font(.system(size: 13, weight: .semibold))
                        Text("返回")
                            .font(.system(size: 12.5, weight: .medium))
                    }
                    .foregroundStyle(MacArtFloatTokens.ink.opacity(0.84))
                }
                .buttonStyle(.plain)

                Spacer()

                Text("曲绘默认规则")
                    .font(.system(size: 15, weight: .semibold))
                    .foregroundStyle(MacArtFloatTokens.ink)
            }
            .shadow(color: .black.opacity(0.75), radius: 3, y: 1)

            ScrollView {
                VStack(alignment: .leading, spacing: 12) {
                    // Preset summary & quick reset / drill-in (parity with iOS SongArtRulesSheet)
                    ruleRow("画面预设") {
                        let summary = store.songArtVisualPresets?.summary ?? "默认自动"
                        Text(summary)
                            .font(.system(size: 12, weight: summary == "默认自动" ? .regular : .medium))
                            .foregroundStyle(summary == "默认自动" ? MacArtFloatTokens.ink.opacity(0.68) : MacArtFloatTokens.warmAmberInk)
                            .padding(.top, 5)
                            .padding(.trailing, 6)
                        if let onOpenPresets {
                            MacArtFloatTextButton(title: "调整…", selected: true, fontSize: 11.5) {
                                onOpenPresets()
                            }
                        }
                        if summary != "默认自动" {
                            MacArtFloatTextButton(title: "重置自动", muted: true, fontSize: 11.5) {
                                Task { _ = await store.selectSongArtVisualPreset(presetID: "preset_auto") }
                            }
                        }
                    }

                    // Default outfit (iOS-synced default_outfit)
                    ruleRow("默认服装") {
                        ForEach(SongArtOutfitChip.allCases) { chip in
                            MacArtFloatTextButton(title: chip.label, selected: currentDefaultOutfit == chip, fontSize: 12) {
                                Task {
                                    _ = await store.updateSongArtSettings(
                                        defaultOutfit: chip.rawValue,
                                        toastMessage: "默认服装已设为：\(chip.label)"
                                    )
                                }
                            }
                        }
                    }

                    // Default draw count (parity with iOS [1,2,3,4,6] + Mac 9)
                    ruleRow("默认张数") {
                        ForEach([1, 2, 3, 4, 6, 9], id: \.self) { n in
                            MacArtFloatTextButton(title: "\(n) 张", selected: settings.drawCount == n, fontSize: 12) {
                                Task { _ = await store.updateSongArtSettings(drawCount: n) }
                            }
                        }
                    }

                    // Default story mode & scenes
                    ruleRow("故事形态") {
                        ForEach(SongArtNarrativeMode.allCases) { mode in
                            MacArtFloatTextButton(title: mode.label, selected: currentStoryMode == mode, fontSize: 12) {
                                let nextScenes = mode == .comic4 ? 4 : settings.storyScenes
                                Task { _ = await store.updateSongArtSettings(storyMode: mode.rawValue, storyScenes: nextScenes) }
                            }
                        }
                    }

                    ruleRow("故事幕数") {
                        ForEach([4, 6], id: \.self) { count in
                            MacArtFloatTextButton(title: "\(count) 幕", selected: settings.storyScenes == count, fontSize: 12) {
                                Task { _ = await store.updateSongArtSettings(storyScenes: count) }
                            }
                        }
                    }

                    Rectangle()
                        .fill(MacArtFloatTokens.ink.opacity(0.12))
                        .frame(height: 0.5)
                        .padding(.vertical, 2)

                    // Auto draw
                    ruleRow("自动画") {
                        ForEach([("off", "不自动"), ("fav", "收藏的歌"), ("all", "每首歌")], id: \.0) { item in
                            MacArtFloatTextButton(title: item.1, selected: autoMode == item.0, fontSize: 12) {
                                rules.autoFavorites = (item.0 == "fav" || item.0 == "all")
                                rules.autoAll = (item.0 == "all")
                                saveRules()
                            }
                        }
                    }

                    // Auto after
                    ruleRow("听满") {
                        ForEach([(0, "一放就画"), (10, "10 秒"), (20, "20 秒"), (30, "30 秒"), (60, "1 分钟")], id: \.0) { item in
                            MacArtFloatTextButton(title: item.1, selected: rules.autoAfter == item.0, fontSize: 12) {
                                rules.autoAfter = item.0
                                saveRules()
                            }
                        }
                    }

                    // Other flags
                    ruleRow("其他") {
                        MacArtFloatTextButton(title: "跟着此刻天气与节日", selected: rules.moment, fontSize: 12) {
                            rules.moment.toggle()
                            saveRules()
                        }
                        MacArtFloatTextButton(title: "同专辑共用一张", selected: rules.albumReuse, fontSize: 12) {
                            rules.albumReuse.toggle()
                            saveRules()
                        }
                    }

                    Rectangle()
                        .fill(MacArtFloatTokens.ink.opacity(0.12))
                        .frame(height: 0.5)
                        .padding(.vertical, 4)

                    // Aesthetic DNA section
                    VStack(alignment: .leading, spacing: 8) {
                        HStack(spacing: 6) {
                            Text("美学 DNA")
                                .font(.system(size: 12.5, weight: .semibold))
                                .foregroundStyle(MacArtFloatTokens.ink.opacity(0.84))
                            Spacer()
                            MacArtFloatTextButton(title: dnaEnabled ? "生效中" : "已停用", selected: dnaEnabled, fontSize: 11.5, disabled: dnaSaving) {
                                dnaEnabled.toggle()
                                saveDNA(enabledOnly: true)
                            }
                            MacArtFloatTextButton(title: dnaAnalyzing ? "看图中…" : "看图进化", fontSize: 11.5, disabled: dnaAnalyzing || dnaSaving) {
                                dnaAnalyzing = true
                                Task {
                                    _ = await store.analyzeSongArtTasteDNA()
                                    syncDNAFromStore()
                                    dnaAnalyzing = false
                                }
                            }
                            MacArtFloatTextButton(title: dnaSaving ? "保存中…" : "保存", prominent: true, fontSize: 11.5, disabled: dnaSaving) {
                                saveDNA(enabledOnly: false)
                            }
                        }

                        TextEditor(text: $dnaSummary)
                            .scrollContentBackground(.hidden)
                            .font(.system(size: 12))
                            .foregroundStyle(MacArtFloatTokens.ink)
                            .frame(height: 76)
                            .padding(8)
                            .background(Color.black.opacity(0.28), in: RoundedRectangle(cornerRadius: 8, style: .continuous))
                            .overlay(RoundedRectangle(cornerRadius: 8).strokeBorder(MacArtFloatTokens.ink.opacity(0.14), lineWidth: 0.6))

                        TextField("最高优先级审美备注（例：偏爱干净留白与柔和胶片感）", text: $dnaNote)
                            .textFieldStyle(.plain)
                            .font(.system(size: 12))
                            .foregroundStyle(MacArtFloatTokens.ink)
                            .padding(.vertical, 5)
                            .overlay(alignment: .bottom) {
                                Rectangle().fill(MacArtFloatTokens.ink.opacity(0.24)).frame(height: 1)
                            }

                        if let dna = store.songArtTasteDNA {
                            let src = dna.source == "vision" ? "看实图归纳" : (dna.source == "manual" ? "已手动编辑" : "默认种子")
                            Text("\(src) · 累计 \(dna.analyzedCount) 张反馈")
                                .font(.system(size: 11))
                                .foregroundStyle(MacArtFloatTokens.ink.opacity(0.52))
                        }
                    }
                }
            }
            .frame(maxHeight: 440)
        }
        .padding(.horizontal, 10)
        .padding(.vertical, 8)
        .task {
            async let sTask: Void = store.loadSongArtSettingsIfNeeded(force: true)
            async let pTask: Void = store.loadSongArtVisualPresets(force: true)
            async let dTask: Void = store.loadSongArtTasteDNA(force: true)
            _ = await (sTask, pTask, dTask)
            rules = SongArtRulesConfig(from: store.songArtSettings)
            syncDNAFromStore()
        }
    }

    private func ruleRow<Content: View>(_ label: String, @ViewBuilder content: () -> Content) -> some View {
        HStack(alignment: .top, spacing: 8) {
            Text(label)
                .font(.system(size: 11.5, weight: .medium))
                .foregroundStyle(MacArtFloatTokens.ink.opacity(0.54))
                .frame(width: 56, alignment: .leading)
                .padding(.top, 5)
            MacWrapChipLayout(horizontalSpacing: 4, verticalSpacing: 4) {
                content()
            }
        }
    }

    private func saveRules() {
        let copy = rules
        Task { _ = await store.updateSongArtRules(copy) }
    }

    private func syncDNAFromStore() {
        guard let dna = store.songArtTasteDNA else { return }
        dnaEnabled = dna.enabled
        dnaSummary = dna.summary
        dnaNote = dna.userNote
    }

    private func saveDNA(enabledOnly: Bool) {
        dnaSaving = true
        let enabled = dnaEnabled
        let sum = dnaSummary
        let note = dnaNote
        Task {
            _ = await store.saveSongArtTasteDNA(
                enabled: enabled,
                summary: enabledOnly ? nil : sum,
                userNote: enabledOnly ? nil : note
            )
            dnaSaving = false
        }
    }
}

// MARK: - 4. Curated "灵感" (Idea / Crossover / Blind Box) Popover

struct MacArtIdeaDrawer: View {
    enum RepriseMode: String, CaseIterable, Identifiable {
        case keepCastSwapStyle
        case keepStyleSwapCast

        var id: String { rawValue }
        var label: String {
            switch self {
            case .keepCastSwapStyle: "保角色 · 换画风"
            case .keepStyleSwapCast: "保画风 · 换跨作角色"
            }
        }
    }

    @Bindable var store: YinqiStore
    let song: Song
    let sourceArt: SongArtImage?
    let onDismiss: () -> Void

    @State private var kind: SongArtIdeaKind = .encounter
    @State private var repriseMode: RepriseMode = .keepCastSwapStyle
    @State private var draft: SongArtIdeaDraft? = nil
    @State private var locks = SongArtIdeaLocks()
    @State private var busy = false

    private var sourceRoles: [SongArtLineupRole] {
        guard let cast = sourceArt?.ideaCast, !cast.isEmpty else { return [] }
        return cast.keys.sorted().flatMap { team in
            (cast[team] ?? []).filter { !$0.isEmpty }.map { SongArtLineupRole(team: team, name: $0) }
        }
    }

    private var hasRepriseContext: Bool {
        !sourceRoles.isEmpty
    }

    private var lyricLines: [String] {
        guard store.currentLyricsSongID == song.id else { return [] }
        return store.currentLyricItems.compactMap(\.lineText).filter { !$0.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty }
    }

    var body: some View {
        VStack(alignment: .leading, spacing: 12) {
            HStack {
                Text(hasRepriseContext ? "用这组角色再演一次" : "这首歌，还能怎么演？")
                    .font(.system(size: 14, weight: .semibold))
                    .foregroundStyle(MacArtFloatTokens.ink)
                Spacer()
                Button(action: onDismiss) {
                    Image(systemName: "xmark")
                        .font(.system(size: 12, weight: .semibold))
                        .foregroundStyle(MacArtFloatTokens.ink.opacity(0.66))
                        .frame(width: 24, height: 24)
                }
                .buttonStyle(.plain)
            }

            if hasRepriseContext {
                HStack(spacing: 4) {
                    ForEach(RepriseMode.allCases) { m in
                        MacArtFloatTextButton(title: m.label, selected: repriseMode == m, fontSize: 11.5) {
                            repriseMode = m
                            seedFromSourceArt()
                        }
                    }
                }
            }

            // 4 Idea Modes
            HStack(spacing: 4) {
                ForEach(SongArtIdeaKind.allCases) { k in
                    MacArtFloatTextButton(title: k.label, selected: kind == k, fontSize: 12) {
                        kind = k
                        locks.premise = false
                        roll()
                    }
                }
            }

            if let draft {
                VStack(alignment: .leading, spacing: 8) {
                    if draft.isBlindMystery {
                        Text("命运盲盒已封口")
                            .font(.system(size: 14, weight: .bold))
                            .foregroundStyle(MacArtFloatTokens.warmAmberInk)
                        Text(draft.prompt)
                            .font(.system(size: 12.5))
                            .foregroundStyle(MacArtFloatTokens.ink.opacity(0.76))
                            .fixedSize(horizontal: false, vertical: true)
                    } else {
                        // Lockable roles + style row
                        MacWrapChipLayout(horizontalSpacing: 6, verticalSpacing: 6) {
                            if !draft.castSummary.isEmpty {
                                lockablePill(
                                    title: locks.roles ? "📌 \(draft.castSummary)" : draft.castSummary,
                                    locked: locks.roles
                                ) {
                                    locks.roles.toggle()
                                }
                            }
                            lockablePill(
                                title: locks.style ? "📌 \(draft.styleLabel)" : draft.styleLabel,
                                locked: locks.style
                            ) {
                                locks.style.toggle()
                            }
                        }

                        // Lockable premise
                        Button {
                            locks.premise.toggle()
                        } label: {
                            VStack(alignment: .leading, spacing: 4) {
                                HStack(spacing: 4) {
                                    Text(draft.title)
                                        .font(.system(size: 13, weight: .bold))
                                        .foregroundStyle(locks.premise ? MacArtFloatTokens.warmAmberInk : MacArtFloatTokens.ink)
                                    if locks.premise {
                                        Text("已钉")
                                            .font(.system(size: 10, weight: .semibold))
                                            .foregroundStyle(MacArtFloatTokens.warmAmber)
                                    }
                                }
                                Text(draft.prompt)
                                    .font(.system(size: 12.5))
                                    .foregroundStyle(MacArtFloatTokens.ink.opacity(0.84))
                                    .multilineTextAlignment(.leading)
                                    .fixedSize(horizontal: false, vertical: true)
                            }
                            .frame(maxWidth: .infinity, alignment: .leading)
                            .padding(10)
                            .background(
                                locks.premise ? MacArtFloatTokens.warmAmber.opacity(0.14) : Color.white.opacity(0.06),
                                in: RoundedRectangle(cornerRadius: 10, style: .continuous)
                            )
                        }
                        .buttonStyle(.plain)
                        .help("点击锁定或解锁这段桥段")
                    }
                }
            }

            // Footer actions
            HStack(spacing: 8) {
                MacArtFloatTextButton(title: "再抽一个", systemImage: "dice", fontSize: 12, disabled: busy) {
                    roll()
                }
                if locks.roles || locks.style || locks.premise {
                    MacArtFloatTextButton(title: "恢复全随机", muted: true, fontSize: 11.5, disabled: busy) {
                        locks = SongArtIdeaLocks()
                    }
                }
                Spacer()
                if let draft, !draft.isBlindMystery {
                    MacArtFloatTextButton(title: "演成故事", fontSize: 12, disabled: busy) {
                        submitIdeaAsStory(draft)
                    }
                }
                MacArtSolidCTA(title: busy ? "排画中…" : "画这一张", compact: true, disabled: busy || draft == nil) {
                    if let draft { submitIdea(draft) }
                }
            }
        }
        .padding(8)
        .frame(width: 416)
        .onAppear {
            if hasRepriseContext {
                kind = .parallel
                seedFromSourceArt()
            } else {
                kind = .encounter
                roll()
            }
        }
    }

    private func seedFromSourceArt() {
        let settings = store.songArtSettings
        let styleCatalog = settings?.styleCatalog ?? SongArtStyleFamily.allDefaultCatalog
        let srcStyleKey = sourceArt?.styleKey ?? ""
        let srcStyleLabel = sourceArt?.styleLabel ?? SongArtStyleFamily.label(forKey: srcStyleKey, in: styleCatalog)

        // 生成基础平行世界桥段，然后严格按 sourceArt 的角色或画风覆盖并钉住对应槽位
        let base = SongArtIdeaGenerator.generate(
            kind: kind,
            catalog: settings?.castCatalog,
            styleCatalog: styleCatalog,
            favorites: settings?.favorites ?? [],
            song: song,
            lyricLines: lyricLines,
            previous: nil,
            locks: SongArtIdeaLocks(),
            excludingPrompt: draft?.prompt
        )
        let rolesToUse: [SongArtLineupRole]
        let styleKeyToUse: String
        let styleLabelToUse: String

        switch repriseMode {
        case .keepCastSwapStyle:
            rolesToUse = sourceRoles.isEmpty ? base.roles : Array(sourceRoles.prefix(3))
            let alt = SongArtIdeaGenerator.pickBlindStyle(
                catalog: styleCatalog,
                excluding: srcStyleKey.isEmpty ? [] : [srcStyleKey]
            )
            styleKeyToUse = alt.key
            styleLabelToUse = alt.label
            locks = SongArtIdeaLocks(roles: !rolesToUse.isEmpty, style: false, premise: false)
        case .keepStyleSwapCast:
            rolesToUse = base.roles
            if !srcStyleKey.isEmpty {
                styleKeyToUse = srcStyleKey
                styleLabelToUse = srcStyleLabel
            } else {
                styleKeyToUse = base.styleKey
                styleLabelToUse = base.styleLabel
            }
            locks = SongArtIdeaLocks(roles: false, style: !srcStyleKey.isEmpty, premise: false)
        }

        let castSummaryText = rolesToUse.isEmpty
            ? base.castSummary
            : rolesToUse.map(\.name).joined(separator: " × ")

        draft = SongArtIdeaDraft(
            kind: kind,
            title: base.title,
            prompt: base.prompt,
            castSummary: castSummaryText,
            roles: rolesToUse,
            styleKey: styleKeyToUse,
            styleLabel: styleLabelToUse,
            isBlindMystery: false
        )
    }

    private func lockablePill(title: String, locked: Bool, action: @escaping () -> Void) -> some View {
        Button(action: action) {
            Text(title)
                .font(.system(size: 12, weight: locked ? .bold : .medium))
                .foregroundStyle(locked ? MacArtFloatTokens.warmAmberInk : MacArtFloatTokens.ink.opacity(0.88))
                .padding(.horizontal, 10)
                .padding(.vertical, 4)
                .background(
                    locked ? MacArtFloatTokens.warmAmber.opacity(0.24) : Color.white.opacity(0.10),
                    in: Capsule()
                )
        }
        .buttonStyle(.plain)
        .help("点击钉住或取消钉住")
    }

    private func roll() {
        let settings = store.songArtSettings
        draft = SongArtIdeaGenerator.generate(
            kind: kind,
            catalog: settings?.castCatalog,
            styleCatalog: settings?.styleCatalog ?? [],
            favorites: settings?.favorites ?? [],
            song: song,
            lyricLines: lyricLines,
            previous: draft,
            locks: locks,
            excludingPrompt: draft?.prompt
        )
    }

    private func submitIdea(_ idea: SongArtIdeaDraft) {
        guard !busy else { return }
        busy = true
        let subject = idea.roles.isEmpty ? "song" : (Set(idea.roles.map(\.team)).count > 1 ? "mix" : "cast")
        Task {
            let ok = await store.submitCreatorDraw(
                for: song,
                mode: .single,
                batchMode: .diff,
                styleMode: "preset",
                styleKey: idea.styleKey,
                subject: subject,
                note: idea.isBlindMystery ? "" : "\(idea.title)：\(idea.prompt)",
                ideaDraft: idea,
                selectedRoles: idea.roles,
                preset: .desktop3x2,
                countOverride: 1
            )
            busy = false
            if ok { onDismiss() }
        }
    }

    private func submitIdeaAsStory(_ idea: SongArtIdeaDraft) {
        guard !busy else { return }
        busy = true
        var castDict: [String: [String]?] = [:]
        for role in idea.roles {
            var arr = (castDict[role.team] ?? nil) ?? []
            if !arr.contains(role.name) { arr.append(role.name) }
            castDict[role.team] = arr
        }
        let subject = castDict.isEmpty ? "song" : (castDict.keys.count > 1 ? "mix" : "cast")
        Task {
            let created = await store.createSongArtStory(
                for: song,
                narrativeMode: .auto,
                sceneCount: 4,
                styleKey: idea.styleKey,
                subject: subject,
                cast: castDict.isEmpty ? nil : castDict,
                note: "\(idea.title)：\(idea.prompt)",
                orientation: .landscape
            )
            busy = false
            if created != nil { onDismiss() }
        }
    }
}
