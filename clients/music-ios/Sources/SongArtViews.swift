import Nuke
import NukeUI
import SwiftUI
import UIKit

// MARK: - Shared Helpers & FlowLayout (SwiftUI Layout Protocol)

func resolveSongArtMediaURL(_ path: String, http: MusicHTTP) -> URL? {
    let clean = path.trimmingCharacters(in: .whitespacesAndNewlines)
    guard !clean.isEmpty else { return nil }
    if clean.hasPrefix("file://") || clean.hasPrefix("https://") || clean.hasPrefix("http://") {
        return URL(string: clean)
    }
    return http.absoluteURL(path: clean)
}

/// 纯 SwiftUI Layout 协议换行流：零 GeometryReader 死循环，用于 4 大家族 19 款画风与芯片组。
struct SongArtFlowLayout: Layout {
    var horizontalSpacing: CGFloat = 10
    var verticalSpacing: CGFloat = 8

    func sizeThatFits(proposal: ProposedViewSize, subviews: Subviews, cache: inout ()) -> CGSize {
        let maxWidth = proposal.width ?? .infinity
        var currentX: CGFloat = 0
        var currentY: CGFloat = 0
        var lineHeight: CGFloat = 0
        var usedWidth: CGFloat = 0

        for subview in subviews {
            let size = subview.sizeThatFits(.unspecified)
            if currentX > 0 && currentX + size.width > maxWidth {
                currentY += lineHeight + verticalSpacing
                currentX = 0
                lineHeight = 0
            }
            usedWidth = max(usedWidth, currentX + size.width)
            lineHeight = max(lineHeight, size.height)
            currentX += size.width + horizontalSpacing
        }

        return CGSize(
            width: maxWidth.isFinite ? maxWidth : usedWidth,
            height: currentY + lineHeight
        )
    }

    func placeSubviews(in bounds: CGRect, proposal: ProposedViewSize, subviews: Subviews, cache: inout ()) {
        var currentX = bounds.minX
        var currentY = bounds.minY
        var lineHeight: CGFloat = 0

        for subview in subviews {
            let size = subview.sizeThatFits(.unspecified)
            if currentX > bounds.minX && currentX + size.width > bounds.maxX {
                currentY += lineHeight + verticalSpacing
                currentX = bounds.minX
                lineHeight = 0
            }
            subview.place(
                at: CGPoint(x: currentX, y: currentY),
                anchor: .topLeading,
                proposal: ProposedViewSize(size)
            )
            lineHeight = max(lineHeight, size.height)
            currentX += size.width + horizontalSpacing
        }
    }
}

// MARK: - 1A: Floating Frameless Creator Overlay (方案 A · 浮字留景 · 无框轻透分层)

struct SongArtFloatingCreatorOverlay: View {
    let song: Song
    @Bindable var store: YinqiStore
    var isLandscape: Bool = false
    var isBrightBackdrop: Bool = false
    var initialStyleKey: String? = nil
    var onExpandedChange: (Bool) -> Void = { _ in }
    var onDismiss: () -> Void

    @Environment(\.accessibilityReduceMotion) private var reduceMotion
    @FocusState private var isNoteFocused: Bool

    @State private var isExpanded = false
    @State private var dragTranslationY: CGFloat = 0

    // Row 0: queue expansion
    @State private var isQueueExpanded = false

    // Row 1: creator mode & default batch count
    @State private var creatorMode: SongArtCreatorMode = .single
    @State private var drawCount: Int = 1
    @State private var batchMode: SongArtBatchMode = .diff
    private static let drawCountChoices: [Int] = [1, 2, 3, 4, 6]

    // Row 2: story params (zero dialogue bubbles!)
    @State private var narrativeMode: SongArtNarrativeMode = .auto
    @State private var storySceneCount: Int = 6

    // Row 3: cast & outfit
    @State private var selectedOutfit: SongArtOutfitChip = .original
    @State private var showStudioSheet = false
    @State private var showCastSheet = false
    @State private var showRulesSheet = false
    @State private var showPresetSheet = false

    // Row 4: 19 styles × 4 families
    @State private var styleMode: String = "auto" // auto | rotate | limited | preset
    @State private var selectedStyleKey: String = "film"
    @State private var stylePool: Set<String> = []
    @State private var showAllStyles = false

    // Row 5: shot chips, unified idea & note
    @State private var showShotChips = false
    @State private var selectedShotChips: Set<SongArtShotChip> = []
    @State private var note: String = ""
    @State private var showIdeaCard = false
    @State private var ideaKind: SongArtIdeaKind = .encounter
    @State private var ideaDraft: SongArtIdeaDraft? = nil
    @State private var ideaLocks = SongArtIdeaLocks()
    @State private var appliedIdeaDraft: SongArtIdeaDraft? = nil

    @State private var haptic = 0
    @State private var didSyncInitialSettings = false

    // MARK: Polarity Colors (Dark Obsidian vs Bright Warm Paper)

    private var primaryInk: Color {
        isBrightBackdrop
            ? Color(red: 28 / 255, green: 27 / 255, blue: 25 / 255)
            : Color(red: 255 / 255, green: 253 / 255, blue: 248 / 255)
    }

    private var secondaryInk: Color {
        isBrightBackdrop
            ? Color(red: 28 / 255, green: 27 / 255, blue: 25 / 255).opacity(0.58)
            : Color(red: 255 / 255, green: 253 / 255, blue: 248 / 255).opacity(0.56)
    }

    private var tertiaryInk: Color {
        isBrightBackdrop
            ? Color(red: 28 / 255, green: 27 / 255, blue: 25 / 255).opacity(0.36)
            : Color(red: 255 / 255, green: 253 / 255, blue: 248 / 255).opacity(0.36)
    }

    private var accentAmber: Color {
        isBrightBackdrop
            ? Color(red: 198 / 255, green: 133 / 255, blue: 22 / 255)
            : Color(red: 229 / 255, green: 169 / 255, blue: 60 / 255)
    }

    private var hairlineColor: Color {
        isBrightBackdrop
            ? Color(red: 28 / 255, green: 27 / 255, blue: 25 / 255).opacity(0.14)
            : Color.white.opacity(0.16)
    }

    private var softErrorColor: Color {
        isBrightBackdrop
            ? Color(red: 192 / 255, green: 56 / 255, blue: 48 / 255)
            : Color(red: 242 / 255, green: 118 / 255, blue: 108 / 255)
    }

    private var backdropBase: Color {
        isBrightBackdrop
            ? Color(red: 246 / 255, green: 244 / 255, blue: 240 / 255)
            : Color(red: 17 / 255, green: 17 / 255, blue: 16 / 255)
    }

    private var styleCatalog: [SongArtStyleChoice] {
        let remote = store.songArtSettings?.styleCatalog ?? []
        return remote.isEmpty ? SongArtStyleFamily.allDefaultCatalog : remote
    }

    private var castCatalog: SongArtCastCatalog {
        if let c = store.songArtSettings?.castCatalog, !c.allUnits.isEmpty {
            return c
        }
        return .fallbackDemo
    }

    private var castSummaryText: String {
        let s = store.songArtSettings
        let base = castCatalog.summaryText(
            subject: s?.subject ?? "song",
            cast: s?.cast,
            count: s?.count
        )
        if let deck = store.currentSongArtDeck?.active, deck.isLocked {
            return "\(base) · \(deck.summaryLabel)"
        }
        return base
    }

    private var isSubmitting: Bool {
        store.isDrawingSongArt || store.isSubmittingSongArtStory
    }

    private var submitButtonTitle: String {
        if isSubmitting { return "排画中…" }
        if creatorMode == .story {
            return "拍 \(storySceneCount) 幕故事"
        }
        if appliedIdeaDraft?.isBlindMystery == true {
            return "开命运盲盒"
        }
        return drawCount > 1 ? "连画 \(drawCount) 张" : "画一张"
    }

    private func selectDefaultDrawCount(_ count: Int, persist: Bool = true) {
        let clamped = max(1, min(9, count))
        haptic += 1
        withAnimation(motionAnim) {
            drawCount = clamped
            if creatorMode != .story {
                creatorMode = clamped > 1 ? .triple : .single
            }
        }
        if persist {
            Task {
                _ = await store.updateSongArtSettings(drawCount: clamped)
            }
        }
    }

    private var motionAnim: Animation {
        reduceMotion ? .easeOut(duration: 0.14) : .snappy(duration: 0.22, extraBounce: 0)
    }

    private func quickTopSection(_ geo: GeometryProxy) -> some View {
        VStack(alignment: .leading, spacing: 12) {
            HStack(spacing: 8) {
                Text("曲绘")
                    .font(.system(size: 16, weight: .bold))
                    .foregroundStyle(primaryInk)

                Spacer(minLength: 6)

                HStack(spacing: 4) {
                    ForEach(Self.drawCountChoices, id: \.self) { n in
                        let selected = drawCount == n
                        Button {
                            selectDefaultDrawCount(n, persist: true)
                        } label: {
                            Text("\(n)张")
                                .font(.system(size: 11.5, weight: selected ? .bold : .medium).monospacedDigit())
                                .foregroundStyle(selected ? (isBrightBackdrop ? .white : .black) : secondaryInk)
                                .padding(.horizontal, 8)
                                .frame(height: 24)
                                .background(
                                    selected ? accentAmber : primaryInk.opacity(0.08),
                                    in: .capsule
                                )
                        }
                        .buttonStyle(.plain)
                        .accessibilityLabel("默认每次画 \(n) 张")
                    }
                }

                Button {
                    haptic += 1
                    onDismiss()
                } label: {
                    Image(systemName: "xmark")
                        .font(.system(size: 13, weight: .semibold))
                        .foregroundStyle(primaryInk.opacity(0.84))
                        .frame(width: 34, height: 34)
                        .background(primaryInk.opacity(0.12), in: .circle)
                        .frame(width: 40, height: 44)
                        .contentShape(Rectangle())
                }
                .buttonStyle(.plain)
                .accessibilityLabel("关闭")
            }

            HStack(spacing: 8) {
                let primaryTitle = drawCount > 1 ? "连画 \(drawCount) 张" : "画一张"
                let primarySubtitle = styleMode == "preset"
                    ? SongArtStyleFamily.label(forKey: selectedStyleKey, in: styleCatalog)
                    : (styleMode == "auto" ? "按歌挑画风" : "按画风轮换")
                quickCreatorTile(icon: "sparkles", title: primaryTitle, subtitle: primarySubtitle, accent: true) {
                    creatorMode = drawCount > 1 ? .triple : .single
                    submitCreation()
                }
                quickCreatorTile(icon: "circle.lefthalf.filled", title: "换种画风", subtitle: "画 \(drawCount) 张 · 随机风", accent: false) {
                    creatorMode = drawCount > 1 ? .triple : .single
                    styleMode = stylePool.isEmpty ? "rotate" : "limited"
                    submitCreation()
                }
                quickCreatorTile(icon: "film.stack", title: "拍连续故事", subtitle: "\(storySceneCount) 幕分镜", accent: false) {
                    creatorMode = .story
                    submitCreation()
                }
            }
            .disabled(isSubmitting)

            Button {
                haptic += 1
                showStudioSheet = true
            } label: {
                HStack(spacing: 6) {
                    Image(systemName: "paintpalette")
                        .font(.caption.weight(.semibold))
                        .foregroundStyle(secondaryInk)
                    Text("曲绘工坊 · 创作设置")
                        .font(.caption.weight(.semibold))
                        .foregroundStyle(secondaryInk)
                    Spacer()
                    Image(systemName: "chevron.right")
                        .font(.caption2.weight(.bold))
                        .foregroundStyle(secondaryInk)
                }
                .padding(.horizontal, 12)
                .padding(.vertical, 9)
                .background(primaryInk.opacity(0.08), in: .rect(cornerRadius: 11, style: .continuous))
            }
            .buttonStyle(.plain)
        }
        .padding(.horizontal, 20)
    }

    private func quickCreatorTile(
        icon: String,
        title: String,
        subtitle: String,
        accent: Bool,
        action: @escaping () -> Void
    ) -> some View {
        Button {
            haptic += 1
            action()
        } label: {
            VStack(spacing: 5) {
                Image(systemName: icon)
                    .font(.system(size: 16, weight: .semibold))
                    .foregroundStyle(accent ? accentAmber : primaryInk.opacity(0.90))
                Text(title)
                    .font(.system(size: 13, weight: .bold))
                    .foregroundStyle(accent ? accentAmber : primaryInk)
                    .lineLimit(1)
                Text(subtitle)
                    .font(.system(size: 10.5))
                    .foregroundStyle(secondaryInk)
                    .lineLimit(1)
            }
            .frame(maxWidth: .infinity)
            .padding(.vertical, 12)
            .padding(.horizontal, 6)
            .background(
                accent ? accentAmber.opacity(0.16) : primaryInk.opacity(0.08),
                in: .rect(cornerRadius: 14, style: .continuous)
            )
            .overlay(
                RoundedRectangle(cornerRadius: 14, style: .continuous)
                    .strokeBorder(accent ? accentAmber.opacity(0.45) : hairlineColor, lineWidth: 0.6)
            )
        }
        .buttonStyle(.plain)
    }

    var body: some View {
        GeometryReader { geo in
            let compactHeight: CGFloat = (!store.currentSongArtQueue.isEmpty || (store.currentSongArtRecentError?.isEmpty == false)) ? 304 : 248
            let clampedDrag = max(0, dragTranslationY)
            let drawerHeight = max(210, compactHeight - clampedDrag)

            ZStack(alignment: .bottom) {
                Color.clear
                    .contentShape(Rectangle())
                    .onTapGesture {
                        isNoteFocused = false
                        onDismiss()
                    }

                VStack(spacing: 0) {
                    VStack(spacing: 0) {
                        drawerTopHandle
                            .padding(.top, 10)
                            .padding(.bottom, 4)

                        quickTopSection(geo)
                            .padding(.bottom, 8)
                    }
                    .contentShape(Rectangle())
                    .gesture(drawerVerticalDragGesture)

                    if !store.currentSongArtQueue.isEmpty || (store.currentSongArtRecentError?.isEmpty == false) {
                        queueStatusRow
                            .padding(.horizontal, 20)
                            .padding(.bottom, 8)
                    }

                    Spacer(minLength: 0)
                        .frame(height: max(12, geo.safeAreaInsets.bottom + 6))
                }
                .frame(maxWidth: .infinity)
                .frame(height: drawerHeight, alignment: .top)
                .background(gradientVeilBackground)
            }
            .ignoresSafeArea(edges: .bottom)
            .animation(motionAnim, value: isQueueExpanded)
        }
        .sheet(isPresented: $showStudioSheet) {
            NavigationStack {
                VStack(spacing: 0) {
                    ScrollView {
                        VStack(alignment: .leading, spacing: 16) {
                            creatorModeRow

                            if creatorMode == .story {
                                storyParamsRow
                                    .transition(.opacity)
                            }

                            castAndOutfitSection

                            styleSection

                            shotChipsSection
                        }
                        .padding(.horizontal, 20)
                        .padding(.top, 12)
                        .padding(.bottom, 16)
                    }
                    .scrollIndicators(.hidden)
                    .scrollDismissesKeyboard(.interactively)

                    Divider().overlay(hairlineColor)

                    footerComposerSection
                        .padding(.horizontal, 20)
                        .padding(.top, 10)
                        .padding(.bottom, 14)
                }
                .background(backdropBase.ignoresSafeArea())
                .navigationTitle("曲绘工坊")
                .navigationBarTitleDisplayMode(.inline)
                .toolbar {
                    ToolbarItem(placement: .topBarLeading) {
                        Button("默认参数") {
                            haptic += 1
                            showRulesSheet = true
                        }
                        .font(.subheadline)
                    }
                    ToolbarItem(placement: .topBarTrailing) {
                        Button("完成") {
                            showStudioSheet = false
                        }
                        .font(.subheadline.weight(.semibold))
                    }
                }
            }
            .preferredColorScheme(isBrightBackdrop ? .light : .dark)
            .presentationDetents([.large])
            .presentationDragIndicator(.visible)
            .sheet(isPresented: $showCastSheet) {
                SongArtCastPickerSheet(song: song, store: store)
            }
            .sheet(isPresented: $showPresetSheet) {
                SongArtPresetSheet(store: store)
            }
            .sheet(isPresented: $showRulesSheet, onDismiss: {
                didSyncInitialSettings = false
                syncInitialPreferences()
            }) {
                SongArtRulesSheet(store: store, contextSong: song)
            }
        }
        .onChange(of: showStudioSheet) { _, open in
            onExpandedChange(open)
        }
        .task {
            async let sTask: Void = store.loadSongArtSettingsIfNeeded(force: true)
            async let dTask: Void = store.loadSongArtDeck(for: song)
            async let pTask: Void = store.loadSongArtVisualPresets(force: true)
            _ = await (sTask, dTask, pTask)
            syncInitialPreferences()
        }
        .onDisappear {
            onExpandedChange(false)
        }
        .sensoryFeedback(.impact(weight: .light), trigger: haptic)
    }

    // MARK: Veil & Drag Gesture

    private var gradientVeilBackground: some View {
        let topFeather: Double = isBrightBackdrop ? 0.68 : 0.62
        let bodyStop: Double = isBrightBackdrop ? 0.90 : 0.86
        let bottomStop: Double = isBrightBackdrop ? 0.95 : 0.92
        return LinearGradient(
            stops: [
                .init(color: backdropBase.opacity(topFeather), location: 0.0),
                .init(color: backdropBase.opacity(bodyStop), location: 0.14),
                .init(color: backdropBase.opacity(bottomStop), location: 1.0)
            ],
            startPoint: .top,
            endPoint: .bottom
        )
        .clipShape(.rect(topLeadingRadius: 24, bottomLeadingRadius: 0, bottomTrailingRadius: 0, topTrailingRadius: 24, style: .continuous))
        .overlay(alignment: .top) {
            Rectangle()
                .fill(hairlineColor.opacity(0.65))
                .frame(height: 0.5)
                .padding(.horizontal, 24)
        }
        .ignoresSafeArea(edges: .bottom)
    }

    private var drawerVerticalDragGesture: some Gesture {
        DragGesture(minimumDistance: 12)
            .onChanged { value in
                let dy = value.translation.height
                let dx = value.translation.width
                guard abs(dy) > abs(dx) * 1.2 else { return }
                dragTranslationY = dy
            }
            .onEnded { value in
                let dy = value.translation.height
                let predicted = value.predictedEndTranslation.height
                withAnimation(motionAnim) {
                    dragTranslationY = 0
                    if dy < -44 || predicted < -85 {
                        showStudioSheet = true
                    } else if dy > 76 || predicted > 140 {
                        isNoteFocused = false
                        onDismiss()
                    }
                }
            }
    }

    private func setExpanded(_ expanded: Bool) {
        guard isExpanded != expanded else { return }
        isExpanded = expanded
        onExpandedChange(expanded)
    }

    // MARK: Top Handle & Minimal Rules Entry

    private var drawerTopHandle: some View {
        Color.clear
            .frame(width: 96, height: 22)
            .overlay {
                Capsule()
                    .fill(primaryInk.opacity(0.28))
                    .frame(width: 36, height: 4)
            }
            .contentShape(Rectangle())
            .onTapGesture {
                haptic += 1
                showStudioSheet = true
            }
    }

    // MARK: Row 0 - Live Queue Status Strip

    private var queueStatusRow: some View {
        VStack(alignment: .leading, spacing: 8) {
            if let first = store.currentSongArtQueue.first {
                HStack(spacing: 8) {
                    Circle()
                        .fill(accentAmber)
                        .frame(width: 6, height: 6)

                    Text("\(first.label) · \(first.stateLabel)")
                        .font(.system(size: 12.5, weight: .medium))
                        .foregroundStyle(primaryInk.opacity(0.9))
                        .lineLimit(1)

                    Spacer(minLength: 6)

                    if store.currentSongArtQueue.count > 1 {
                        Button {
                            haptic += 1
                            withAnimation(motionAnim) {
                                isQueueExpanded.toggle()
                            }
                        } label: {
                            Text(isQueueExpanded ? "收起" : "全部 \(store.currentSongArtQueue.count) ▸")
                                .font(.system(size: 12, weight: .medium))
                                .foregroundStyle(secondaryInk)
                        }
                        .buttonStyle(.plain)
                    }

                    Button {
                        haptic += 1
                        Task { _ = await store.cancelSongArtQueueItem(first) }
                    } label: {
                        Text("撤回")
                            .font(.system(size: 12, weight: .semibold))
                            .foregroundStyle(accentAmber)
                    }
                    .buttonStyle(.plain)
                }

                if isQueueExpanded && store.currentSongArtQueue.count > 1 {
                    VStack(alignment: .leading, spacing: 6) {
                        ForEach(store.currentSongArtQueue.dropFirst()) { item in
                            HStack(spacing: 8) {
                                Circle()
                                    .fill(accentAmber.opacity(0.55))
                                    .frame(width: 4.5, height: 4.5)
                                Text("\(item.label) · \(item.stateLabel)")
                                    .font(.system(size: 12))
                                    .foregroundStyle(secondaryInk)
                                    .lineLimit(1)
                                Spacer(minLength: 6)
                                Button {
                                    haptic += 1
                                    Task { _ = await store.cancelSongArtQueueItem(item) }
                                } label: {
                                    Text("撤回")
                                        .font(.system(size: 11.5, weight: .medium))
                                        .foregroundStyle(secondaryInk)
                                }
                                .buttonStyle(.plain)
                            }
                        }
                    }
                    .padding(.leading, 12)
                }
            } else if let err = store.currentSongArtRecentError, !err.isEmpty {
                HStack(spacing: 6) {
                    Circle()
                        .fill(softErrorColor)
                        .frame(width: 6, height: 6)
                    Text("上次未画成，可换个画风再试")
                        .font(.system(size: 12.5, weight: .medium))
                        .foregroundStyle(softErrorColor)
                        .lineLimit(1)
                    Spacer()
                }
            }

            Rectangle()
                .fill(hairlineColor)
                .frame(height: 0.5)
        }
    }

    // MARK: Row 1 - Creator Mode (画曲绘 1/2/3/4/6 张 · 连续故事)

    private var creatorModeRow: some View {
        VStack(alignment: .leading, spacing: 10) {
            HStack(alignment: .center, spacing: 18) {
                floatingChoiceText(
                    "画曲绘",
                    selected: creatorMode != .story,
                    fontSize: 15
                ) {
                    haptic += 1
                    withAnimation(motionAnim) {
                        creatorMode = drawCount > 1 ? .triple : .single
                    }
                }

                floatingChoiceText(
                    "连续故事",
                    selected: creatorMode == .story,
                    fontSize: 15
                ) {
                    haptic += 1
                    withAnimation(motionAnim) {
                        creatorMode = .story
                        storySceneCount = narrativeMode.defaultSceneCount
                    }
                }

                Spacer(minLength: 8)

                if creatorMode != .story && drawCount > 1 {
                    Button {
                        haptic += 1
                        withAnimation(motionAnim) {
                            batchMode = (batchMode == .diff) ? .same : .diff
                        }
                    } label: {
                        Text(batchMode.label)
                            .font(.system(size: 12.5, weight: .medium))
                            .foregroundStyle(accentAmber)
                    }
                    .buttonStyle(.plain)
                    .transition(.opacity)
                }
            }

            if creatorMode != .story {
                HStack(spacing: 12) {
                    Text("张数")
                        .font(.system(size: 12, weight: .medium))
                        .foregroundStyle(tertiaryInk)

                    ForEach(Self.drawCountChoices, id: \.self) { n in
                        floatingChoiceText(
                            "\(n) 张",
                            selected: drawCount == n,
                            fontSize: 13
                        ) {
                            selectDefaultDrawCount(n, persist: true)
                        }
                    }
                    Spacer()
                }
                .transition(.opacity)
            }
        }
    }

    // MARK: Row 2 - Continuous Story Parameters (Strictly NO dialogue bubble switch)

    private var storyParamsRow: some View {
        VStack(alignment: .leading, spacing: 10) {
            HStack(spacing: 14) {
                ForEach(SongArtNarrativeMode.allCases) { mode in
                    floatingChoiceText(
                        mode.label,
                        selected: narrativeMode == mode,
                        fontSize: 13.5
                    ) {
                        haptic += 1
                        withAnimation(motionAnim) {
                            narrativeMode = mode
                            storySceneCount = mode.defaultSceneCount
                        }
                    }
                }
            }

            HStack(spacing: 16) {
                Text("幕数")
                    .font(.system(size: 12, weight: .medium))
                    .foregroundStyle(tertiaryInk)

                ForEach([4, 6], id: \.self) { count in
                    floatingChoiceText(
                        "\(count) 幕",
                        selected: storySceneCount == count,
                        fontSize: 13
                    ) {
                        haptic += 1
                        withAnimation(motionAnim) {
                            storySceneCount = count
                        }
                    }
                }
                Spacer()
            }
        }
    }

    // MARK: Row 3 - Cast Summary & 6-Tier Outfit Quick Pick

    private var castAndOutfitSection: some View {
        VStack(alignment: .leading, spacing: 10) {
            Button {
                haptic += 1
                showCastSheet = true
            } label: {
                HStack(spacing: 8) {
                    Text("画谁")
                        .font(.system(size: 12, weight: .medium))
                        .foregroundStyle(tertiaryInk)

                    Text(castSummaryText)
                        .font(.system(size: 13.5, weight: .semibold))
                        .foregroundStyle(primaryInk)
                        .lineLimit(1)

                    Image(systemName: "chevron.down")
                        .font(.system(size: 10, weight: .semibold))
                        .foregroundStyle(secondaryInk)

                    Spacer()
                }
                .contentShape(Rectangle())
            }
            .buttonStyle(.plain)

            Button {
                haptic += 1
                showPresetSheet = true
            } label: {
                HStack(spacing: 8) {
                    Text("预设")
                        .font(.system(size: 12, weight: .medium))
                        .foregroundStyle(tertiaryInk)

                    let summary = store.songArtVisualPresets?.summary ?? "默认自动"
                    Text(summary)
                        .font(.system(size: 13.5, weight: summary == "默认自动" ? .medium : .semibold))
                        .foregroundStyle(summary == "默认自动" ? secondaryInk : accentAmber)
                        .lineLimit(1)

                    Image(systemName: "chevron.down")
                        .font(.system(size: 10, weight: .semibold))
                        .foregroundStyle(secondaryInk)

                    Spacer()
                }
                .contentShape(Rectangle())
            }
            .buttonStyle(.plain)

            HStack(spacing: 12) {
                Text("服装")
                    .font(.system(size: 12, weight: .medium))
                    .foregroundStyle(tertiaryInk)

                SongArtFlowLayout(horizontalSpacing: 12, verticalSpacing: 6) {
                    ForEach(SongArtOutfitChip.allCases) { outfit in
                        floatingChoiceText(
                            outfit.shortLabel,
                            selected: selectedOutfit == outfit,
                            fontSize: 13
                        ) {
                            haptic += 1
                            withAnimation(motionAnim) {
                                selectedOutfit = outfit
                            }
                        }
                    }
                }
            }
        }
    }
}

// MARK: - SongArtFloatingCreatorOverlay (Styles, Ideas, Submit & Helpers)

extension SongArtFloatingCreatorOverlay {
    // MARK: Row 4 - 19 Styles × 4 Families (No Horizontal Scroll Wall!)

    private var styleSection: some View {
        let grouped = SongArtStyleFamily.grouped(from: styleCatalog)
        let isPoolMode = (styleMode == "rotate" || styleMode == "limited")
        let quickChoices = SongArtStyleFamily.quickStyleChoices(
            favoriteStyles: store.songArtSettings?.favoriteStyles ?? [],
            catalog: styleCatalog,
            limit: 2
        )
        let quickKeys = Set(quickChoices.map(\.key))
        let pickedCustomStyle: SongArtStyleChoice? = {
            guard styleMode == "preset", !quickKeys.contains(selectedStyleKey) else { return nil }
            return styleCatalog.first(where: { $0.key == selectedStyleKey })
                ?? SongArtStyleFamily.allDefaultCatalog.first(where: { $0.key == selectedStyleKey })
        }()

        return VStack(alignment: .leading, spacing: 10) {
            SongArtFlowLayout(horizontalSpacing: 14, verticalSpacing: 8) {
                Text("画风")
                    .font(.system(size: 12, weight: .medium))
                    .foregroundStyle(tertiaryInk)
                    .padding(.top, 2)

                floatingChoiceText("按歌挑", selected: styleMode == "auto", fontSize: 13.5) {
                    haptic += 1
                    withAnimation(motionAnim) { styleMode = "auto" }
                }

                floatingChoiceText(
                    isPoolMode && !stylePool.isEmpty ? "轮换(\(stylePool.count))" : "轮换",
                    selected: isPoolMode,
                    fontSize: 13.5
                ) {
                    haptic += 1
                    withAnimation(motionAnim) {
                        styleMode = stylePool.isEmpty ? "rotate" : "limited"
                    }
                }

                ForEach(quickChoices) { choice in
                    floatingChoiceText(
                        choice.label,
                        selected: styleMode == "preset" && selectedStyleKey == choice.key,
                        showPoolDot: isPoolMode && stylePool.contains(choice.key),
                        fontSize: 13.5
                    ) {
                        handleStyleTap(key: choice.key)
                    }
                }

                if let custom = pickedCustomStyle {
                    floatingChoiceText(custom.label, selected: true, fontSize: 13.5) {
                        haptic += 1
                        withAnimation(motionAnim) {
                            showAllStyles = true
                            setExpanded(true)
                        }
                    }
                }

                Button {
                    haptic += 1
                    withAnimation(motionAnim) {
                        showAllStyles.toggle()
                        if showAllStyles {
                            setExpanded(true)
                        }
                    }
                } label: {
                    Text(showAllStyles ? "收起 ▴" : "全部 \(grouped.reduce(0) { $0 + $1.styles.count }) 款 ▾")
                        .font(.system(size: 13, weight: .medium))
                        .foregroundStyle(showAllStyles ? accentAmber : secondaryInk)
                        .padding(.bottom, 3)
                }
                .buttonStyle(.plain)
            }

            if showAllStyles {
                VStack(alignment: .leading, spacing: 12) {
                    ForEach(grouped, id: \.family.id) { group in
                        VStack(alignment: .leading, spacing: 6) {
                            Text(group.family.title)
                                .font(.system(size: 11, weight: .semibold))
                                .foregroundStyle(tertiaryInk)

                            SongArtFlowLayout(horizontalSpacing: 13, verticalSpacing: 8) {
                                ForEach(group.styles) { choice in
                                    let isFixedSelected = (styleMode == "preset" && selectedStyleKey == choice.key)
                                    let inPool = isPoolMode && stylePool.contains(choice.key)
                                    floatingChoiceText(
                                        choice.label,
                                        selected: isFixedSelected || inPool,
                                        showPoolDot: inPool,
                                        fontSize: 13
                                    ) {
                                        handleStyleTap(key: choice.key)
                                    }
                                }
                            }
                        }
                    }
                }
                .padding(.top, 2)
                .transition(.opacity)
            }
        }
    }

    private func handleStyleTap(key: String) {
        haptic += 1
        withAnimation(motionAnim) {
            if styleMode == "rotate" || styleMode == "limited" {
                if stylePool.contains(key) {
                    stylePool.remove(key)
                } else {
                    stylePool.insert(key)
                }
                styleMode = stylePool.isEmpty ? "rotate" : "limited"
            } else {
                styleMode = "preset"
                selectedStyleKey = key
            }
        }
    }

    // MARK: Shot & Atmosphere Chips (Expandable)

    private var shotChipsSection: some View {
        VStack(alignment: .leading, spacing: 8) {
            Button {
                haptic += 1
                withAnimation(motionAnim) {
                    showShotChips.toggle()
                }
            } label: {
                HStack(spacing: 6) {
                    Text(selectedShotChips.isEmpty ? "镜头氛围" : "镜头氛围 · \(selectedShotChips.count)")
                        .font(.system(size: 12.5, weight: .medium))
                        .foregroundStyle(selectedShotChips.isEmpty ? secondaryInk : accentAmber)
                    Image(systemName: showShotChips ? "chevron.up" : "chevron.down")
                        .font(.system(size: 9.5, weight: .semibold))
                        .foregroundStyle(tertiaryInk)
                }
            }
            .buttonStyle(.plain)

            if showShotChips {
                SongArtFlowLayout(horizontalSpacing: 12, verticalSpacing: 8) {
                    ForEach(SongArtShotChip.allCases) { chip in
                        let active = selectedShotChips.contains(chip)
                        floatingChoiceText(chip.label, selected: active, fontSize: 13) {
                            haptic += 1
                            withAnimation(motionAnim) {
                                if active {
                                    selectedShotChips.remove(chip)
                                } else {
                                    selectedShotChips.insert(chip)
                                }
                            }
                        }
                    }
                }
                .transition(.opacity)
            }
        }
    }

    // MARK: Row 5 - Unified Idea Card + Frameless Note Input + Sole Amber Submit Button

    private var footerComposerSection: some View {
        VStack(alignment: .leading, spacing: 12) {
            if showIdeaCard {
                unifiedIdeaPreviewCard
                    .transition(.opacity)
            }

            if let applied = appliedIdeaDraft, !showIdeaCard {
                HStack(spacing: 8) {
                    Image(systemName: applied.kind.icon)
                        .font(.system(size: 11, weight: .semibold))
                        .foregroundStyle(accentAmber)
                    Text("\(applied.title) · \(applied.castSummary)")
                        .font(.system(size: 12, weight: .medium))
                        .foregroundStyle(primaryInk.opacity(0.86))
                        .lineLimit(1)
                    Spacer()
                    Button {
                        haptic += 1
                        withAnimation(motionAnim) { appliedIdeaDraft = nil }
                    } label: {
                        Image(systemName: "xmark")
                            .font(.system(size: 10, weight: .semibold))
                            .foregroundStyle(secondaryInk)
                            .padding(4)
                    }
                    .buttonStyle(.plain)
                }
            }

            HStack(alignment: .bottom, spacing: 10) {
                VStack(spacing: 6) {
                    TextField(
                        "",
                        text: $note,
                        prompt: Text("写一句画面想法…").foregroundStyle(tertiaryInk)
                    )
                    .font(.system(size: 14.5))
                    .foregroundStyle(primaryInk)
                    .tint(accentAmber)
                    .focused($isNoteFocused)
                    .submitLabel(.done)
                    .onChange(of: note) { _, newValue in
                        if appliedIdeaDraft?.isBlindMystery == true && !newValue.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty {
                            appliedIdeaDraft = nil
                        }
                    }

                    Rectangle()
                        .fill(isNoteFocused ? accentAmber : hairlineColor)
                        .frame(height: isNoteFocused ? 1.0 : 0.5)
                }

                Button {
                    haptic += 1
                    withAnimation(motionAnim) {
                        if !showIdeaCard {
                            if ideaDraft == nil {
                                ideaDraft = rollIdea(kind: ideaKind)
                            }
                            showIdeaCard = true
                        } else {
                            showIdeaCard = false
                        }
                    }
                } label: {
                    HStack(spacing: 4) {
                        Image(systemName: "dice")
                            .font(.system(size: 12.5, weight: .semibold))
                        Text("抽灵感")
                            .font(.system(size: 12.5, weight: .semibold))
                    }
                    .foregroundStyle(showIdeaCard ? accentAmber : primaryInk.opacity(0.86))
                    .padding(.vertical, 6)
                    .padding(.horizontal, 4)
                }
                .buttonStyle(.plain)
            }

            HStack(spacing: 10) {
                Button {
                    saveCurrentAsDefaults()
                } label: {
                    Text("设为默认")
                        .font(.system(size: 13.5, weight: .semibold))
                        .foregroundStyle(primaryInk.opacity(0.88))
                        .padding(.horizontal, 14)
                        .padding(.vertical, 13)
                        .background(primaryInk.opacity(0.10), in: .capsule)
                }
                .buttonStyle(.plain)
                .disabled(isSubmitting)

                Button {
                    submitCreation()
                } label: {
                    HStack(spacing: 8) {
                        if isSubmitting {
                            ProgressView()
                                .controlSize(.small)
                                .tint(isBrightBackdrop ? Color.white : Color(red: 17 / 255, green: 17 / 255, blue: 16 / 255))
                        }
                        Text(submitButtonTitle)
                            .font(.system(size: 15, weight: .semibold))
                    }
                    .foregroundStyle(isBrightBackdrop ? Color.white : Color(red: 17 / 255, green: 17 / 255, blue: 16 / 255))
                    .frame(maxWidth: .infinity)
                    .padding(.vertical, 13)
                    .background(accentAmber, in: .capsule)
                }
                .buttonStyle(.plain)
                .disabled(isSubmitting)
            }
        }
    }

    private var unifiedIdeaPreviewCard: some View {
        let draft = ideaDraft ?? rollIdea(kind: ideaKind)
        return VStack(alignment: .leading, spacing: 8) {
            HStack(spacing: 12) {
                ScrollView(.horizontal, showsIndicators: false) {
                    HStack(spacing: 13) {
                        ForEach(SongArtIdeaKind.allCases) { kind in
                            floatingChoiceText(kind.label, selected: ideaKind == kind, fontSize: 12.5) {
                                haptic += 1
                                withAnimation(motionAnim) {
                                    ideaKind = kind
                                    ideaLocks = SongArtIdeaLocks()
                                    ideaDraft = rollIdea(kind: kind)
                                }
                            }
                        }
                    }
                }
                Button {
                    haptic += 1
                    withAnimation(motionAnim) { showIdeaCard = false }
                } label: {
                    Image(systemName: "xmark")
                        .font(.system(size: 11, weight: .semibold))
                        .foregroundStyle(secondaryInk)
                }
                .buttonStyle(.plain)
            }

            if !draft.isBlindMystery {
                HStack(spacing: 8) {
                    ideaLockChip(label: draft.castSummary, locked: ideaLocks.roles) {
                        haptic += 1
                        ideaLocks.roles.toggle()
                    }
                    ideaLockChip(label: draft.styleLabel, locked: ideaLocks.style) {
                        haptic += 1
                        ideaLocks.style.toggle()
                    }
                    Spacer(minLength: 0)
                }
            } else {
                Text(draft.castSummary)
                    .font(.system(size: 12, weight: .semibold))
                    .foregroundStyle(accentAmber)
                    .lineLimit(1)
            }

            Button {
                guard !draft.isBlindMystery else { return }
                haptic += 1
                ideaLocks.premise.toggle()
            } label: {
                HStack(alignment: .top, spacing: 6) {
                    Text(draft.prompt)
                        .font(.system(size: 13))
                        .foregroundStyle(primaryInk.opacity(0.9))
                        .multilineTextAlignment(.leading)
                        .lineLimit(2)
                        .fixedSize(horizontal: false, vertical: true)
                    if !draft.isBlindMystery && ideaLocks.premise {
                        Image(systemName: "lock.fill")
                            .font(.system(size: 10, weight: .semibold))
                            .foregroundStyle(accentAmber)
                            .padding(.top, 2)
                    }
                }
            }
            .buttonStyle(.plain)

            HStack(spacing: 16) {
                Button {
                    haptic += 1
                    withAnimation(motionAnim) {
                        ideaDraft = rollIdea(kind: ideaKind, previous: draft, locks: ideaLocks, excluding: draft.prompt)
                    }
                } label: {
                    Text("换一个")
                        .font(.system(size: 12.5, weight: .medium))
                        .foregroundStyle(secondaryInk)
                }
                .buttonStyle(.plain)

                Button {
                    haptic += 1
                    withAnimation(motionAnim) {
                        appliedIdeaDraft = draft
                        if !draft.isBlindMystery {
                            note = draft.prompt
                            if !draft.styleKey.isEmpty {
                                styleMode = "preset"
                                selectedStyleKey = draft.styleKey
                            }
                        } else {
                            note = ""
                        }
                        showIdeaCard = false
                    }
                } label: {
                    Text(draft.isBlindMystery ? "选用盲盒" : "填入想法")
                        .font(.system(size: 12.5, weight: .semibold))
                        .foregroundStyle(accentAmber)
                }
                .buttonStyle(.plain)

                Spacer()
                if !draft.isBlindMystery {
                    Text("轻点标签可锁定")
                        .font(.system(size: 10.5))
                        .foregroundStyle(tertiaryInk)
                }
            }
        }
        .padding(.horizontal, 14)
        .padding(.vertical, 11)
        .background(
            backdropBase.opacity(isBrightBackdrop ? 0.82 : 0.72),
            in: .rect(cornerRadius: 14, style: .continuous)
        )
        .overlay(
            RoundedRectangle(cornerRadius: 14, style: .continuous)
                .strokeBorder(hairlineColor, lineWidth: 0.5)
        )
    }

    private func ideaLockChip(label: String, locked: Bool, action: @escaping () -> Void) -> some View {
        Button(action: action) {
            HStack(spacing: 4) {
                if locked {
                    Image(systemName: "lock.fill")
                        .font(.system(size: 9.5, weight: .semibold))
                }
                Text(label)
                    .font(.system(size: 11.5, weight: .semibold))
                    .lineLimit(1)
            }
            .foregroundStyle(locked ? accentAmber : primaryInk.opacity(0.84))
            .padding(.horizontal, 8)
            .padding(.vertical, 3.5)
            .background(
                (locked ? accentAmber.opacity(0.16) : hairlineColor.opacity(0.45)),
                in: .capsule
            )
        }
        .buttonStyle(.plain)
    }

    // MARK: Frameless Floating Typography Choice

    private func floatingChoiceText(
        _ title: String,
        selected: Bool,
        showPoolDot: Bool = false,
        fontSize: CGFloat = 13.5,
        action: @escaping () -> Void
    ) -> some View {
        Button(action: action) {
            VStack(spacing: 3) {
                HStack(spacing: 4) {
                    if showPoolDot {
                        Circle()
                            .fill(accentAmber)
                            .frame(width: 4.5, height: 4.5)
                    }
                    Text(title)
                        .font(.system(size: fontSize, weight: selected ? .semibold : .regular))
                        .foregroundStyle(selected ? primaryInk : secondaryInk)
                        .lineLimit(1)
                }

                Capsule()
                    .fill(selected ? accentAmber : Color.clear)
                    .frame(width: 18, height: 2)
            }
            .padding(.horizontal, 4)
            .padding(.vertical, 5)
            .contentShape(Rectangle())
        }
        .buttonStyle(.plain)
    }

    // MARK: Sync & Submit Actions

    private func syncInitialPreferences() {
        guard !didSyncInitialSettings else { return }
        didSyncInitialSettings = true

        if let s = store.songArtSettings {
            let savedCount = max(1, min(9, s.drawCount))
            drawCount = savedCount
            if creatorMode != .story {
                creatorMode = savedCount > 1 ? .triple : .single
            }
            styleMode = s.style.isEmpty ? "auto" : s.style
            selectedStyleKey = s.styleFixed.isEmpty ? "film" : s.styleFixed
            stylePool = Set(s.stylePool)
            selectedOutfit = SongArtOutfitChip(rawValue: s.defaultOutfit) ?? .original
            narrativeMode = SongArtNarrativeMode(rawValue: s.storyMode) ?? .auto
            storySceneCount = (s.storyScenes == 4) ? 4 : 6
        }
        if let initStyle = initialStyleKey?.trimmingCharacters(in: .whitespacesAndNewlines),
           !initStyle.isEmpty, initStyle != "auto" {
            styleMode = "preset"
            selectedStyleKey = initStyle
        }
        if let seed = store.pendingArtLyricSeed?.trimmingCharacters(in: .whitespacesAndNewlines),
           !seed.isEmpty {
            store.pendingArtLyricSeed = nil
            ideaKind = .lyric
            note = "以这句歌词为画面中心：「\(seed)」"
            setExpanded(true)
        }
    }

    private var playableLyricLines: [String] {
        guard store.currentLyricsSongID == song.id else { return [] }
        return store.currentLyricItems.compactMap { item -> String? in
            guard item.isPlayableLine, let text = item.lineText else { return nil }
            let trimmed = text.trimmingCharacters(in: .whitespacesAndNewlines)
            return trimmed.count >= 4 ? trimmed : nil
        }
    }

    private func rollIdea(
        kind: SongArtIdeaKind,
        previous: SongArtIdeaDraft? = nil,
        locks: SongArtIdeaLocks = SongArtIdeaLocks(),
        excluding: String? = nil
    ) -> SongArtIdeaDraft {
        SongArtIdeaGenerator.generate(
            kind: kind,
            catalog: castCatalog,
            styleCatalog: styleCatalog,
            favorites: store.songArtSettings?.favorites ?? [],
            song: song,
            lyricLines: playableLyricLines,
            previous: previous,
            locks: locks,
            excludingPrompt: excluding
        )
    }

    private func saveCurrentAsDefaults() {
        haptic += 1
        let resolvedStyleMode = (styleMode == "limited" && stylePool.isEmpty) ? "rotate" : styleMode
        let resolvedPool = stylePool.isEmpty ? nil : Array(stylePool).sorted()
        Task {
            _ = await store.updateSongArtSettings(
                style: resolvedStyleMode,
                styleFixed: selectedStyleKey,
                stylePool: resolvedPool,
                drawCount: drawCount,
                defaultOutfit: selectedOutfit.rawValue,
                storyMode: narrativeMode.rawValue,
                storyScenes: storySceneCount,
                toastMessage: "已将默认张数（\(drawCount)张）、画风与服装设为默认"
            )
        }
    }

    private func submitCreation() {
        haptic += 1
        isNoteFocused = false
        let orient = SongArtOrientation(isLandscape: isLandscape)
        let subject = store.songArtSettings?.subject ?? "song"
        let cast = store.songArtSettings?.cast

        Task {
            if creatorMode == .story {
                let storyStyleKey = (styleMode == "preset") ? selectedStyleKey : ""
                let storyPool: [String]? = (styleMode == "limited" || styleMode == "rotate") && !stylePool.isEmpty
                    ? Array(stylePool).sorted()
                    : nil
                let story = await store.createSongArtStory(
                    for: song,
                    narrativeMode: narrativeMode,
                    sceneCount: storySceneCount,
                    styleKey: storyStyleKey,
                    stylePool: storyPool,
                    subject: subject,
                    cast: cast,
                    outfit: selectedOutfit,
                    note: note,
                    orientation: orient
                )
                if story != nil {
                    showStudioSheet = false
                    store.preferredPlayerMode = .art
                    onDismiss()
                }
            } else {
                let preset: SongArtAspectPreset = isLandscape ? .desktop3x2 : .mobileFull
                let ok = await store.submitCreatorDraw(
                    for: song,
                    mode: drawCount > 1 ? .triple : .single,
                    drawCount: drawCount,
                    batchMode: batchMode,
                    styleMode: styleMode,
                    styleKey: selectedStyleKey,
                    stylePool: Array(stylePool).sorted(),
                    subject: subject,
                    outfit: selectedOutfit,
                    shotChips: Array(selectedShotChips),
                    note: note,
                    ideaDraft: appliedIdeaDraft,
                    preset: preset
                )
                if ok {
                    if store.activeStory(forLandscape: isLandscape) != nil {
                        store.selectActiveStory(nil, forSong: song.id)
                    }
                    showStudioSheet = false
                    store.preferredPlayerMode = .art
                    onDismiss()
                }
            }
        }
    }
}

// MARK: - Inline Light Repair Bar (大图原地轻修补条，保持 70%+ 大图可见)

struct SongArtInlineRepairBar: View {
    let target: SongArtRepairTarget
    @Bindable var store: YinqiStore
    var onFollowStyle: ((String) -> Void)? = nil
    var onDismiss: () -> Void

    @Environment(\.accessibilityReduceMotion) private var reduceMotion
    @FocusState private var isInputFocused: Bool

    @State private var note = ""
    @State private var haptic = 0

    private var trimmedNote: String {
        note.trimmingCharacters(in: .whitespacesAndNewlines)
    }

    private var accentAmber: Color {
        Color(red: 229 / 255, green: 169 / 255, blue: 60 / 255)
    }

    private var warmWhite: Color {
        Color(red: 255 / 255, green: 253 / 255, blue: 248 / 255)
    }

    private var motionAnim: Animation {
        reduceMotion ? .easeOut(duration: 0.14) : .snappy(duration: 0.20, extraBounce: 0)
    }

    var body: some View {
        VStack(alignment: .leading, spacing: 10) {
            HStack(spacing: 10) {
                Text("局部修补")
                    .font(.system(size: 13.5, weight: .semibold))
                    .foregroundStyle(warmWhite)

                if let style = target.styleLabel, !style.isEmpty {
                    Text(style)
                        .font(.system(size: 12))
                        .foregroundStyle(warmWhite.opacity(0.56))
                        .lineLimit(1)
                }

                Spacer(minLength: 8)

                if let onFollowStyle, let key = target.styleKey, !key.isEmpty {
                    Button {
                        haptic += 1
                        isInputFocused = false
                        onFollowStyle(key)
                    } label: {
                        Text("沿用画风再画")
                            .font(.system(size: 12, weight: .medium))
                            .foregroundStyle(accentAmber)
                    }
                    .buttonStyle(.plain)
                }

                Button {
                    haptic += 1
                    isInputFocused = false
                    onDismiss()
                } label: {
                    Image(systemName: "xmark")
                        .font(.system(size: 12, weight: .semibold))
                        .foregroundStyle(warmWhite.opacity(0.68))
                        .frame(width: 44, height: 44)
                        .contentShape(Rectangle())
                }
                .buttonStyle(.plain)
            }

            // 5 Quick Repair Chips: appends without clearing user text!
            SongArtFlowLayout(horizontalSpacing: 8, verticalSpacing: 6) {
                ForEach(SongArtRepairChip.presets) { chip in
                    let active = SongArtRepairChip.containsChip(chip, in: note)
                    Button {
                        haptic += 1
                        withAnimation(motionAnim) {
                            if active {
                                note = SongArtRepairChip.toggleChip(chip, in: note)
                            } else {
                                note = SongArtRepairChip.appendChip(chip, to: note)
                            }
                        }
                    } label: {
                        Text(chip.label)
                            .font(.system(size: 12, weight: active ? .semibold : .medium))
                            .foregroundStyle(active ? Color(red: 17 / 255, green: 17 / 255, blue: 16 / 255) : warmWhite.opacity(0.88))
                            .padding(.horizontal, 11)
                            .padding(.vertical, 6)
                            .background(
                                active ? accentAmber : Color.white.opacity(0.12),
                                in: .capsule
                            )
                    }
                    .buttonStyle(.plain)
                }
            }

            HStack(alignment: .bottom, spacing: 10) {
                VStack(spacing: 5) {
                    TextField(
                        "",
                        text: $note,
                        prompt: Text("指出画面哪一处需要修补…").foregroundStyle(warmWhite.opacity(0.40)),
                        axis: .vertical
                    )
                    .lineLimit(1...3)
                    .font(.system(size: 14))
                    .foregroundStyle(warmWhite)
                    .tint(accentAmber)
                    .focused($isInputFocused)

                    Rectangle()
                        .fill(isInputFocused ? accentAmber : Color.white.opacity(0.18))
                        .frame(height: isInputFocused ? 1.0 : 0.5)
                }

                Button {
                    submitRepair()
                } label: {
                    HStack(spacing: 5) {
                        if store.isDrawingSongArt {
                            ProgressView()
                                .controlSize(.small)
                                .tint(Color(red: 17 / 255, green: 17 / 255, blue: 16 / 255))
                        }
                        Text(store.isDrawingSongArt ? "提交中" : "修补")
                            .font(.system(size: 13.5, weight: .semibold))
                    }
                    .foregroundStyle(Color(red: 17 / 255, green: 17 / 255, blue: 16 / 255))
                    .padding(.horizontal, 16)
                    .padding(.vertical, 8)
                    .background(accentAmber.opacity(trimmedNote.isEmpty ? 0.36 : 1.0), in: .capsule)
                }
                .buttonStyle(.plain)
                .disabled(trimmedNote.isEmpty || store.isDrawingSongArt)
            }
        }
        .padding(.horizontal, 18)
        .padding(.top, 14)
        .padding(.bottom, 16)
        .background(
            Color(red: 17 / 255, green: 17 / 255, blue: 16 / 255).opacity(0.92),
            in: .rect(cornerRadius: 20, style: .continuous)
        )
        .overlay(
            RoundedRectangle(cornerRadius: 20, style: .continuous)
                .strokeBorder(Color.white.opacity(0.14), lineWidth: 0.5)
        )
        .sensoryFeedback(.impact(weight: .light), trigger: haptic)
    }

    private func submitRepair() {
        haptic += 1
        isInputFocused = false
        let clean = trimmedNote
        guard !clean.isEmpty else { return }
        if store.isDemoMode {
            store.showToast("已排入局部修补（演示）")
            onDismiss()
            return
        }
        Task {
            let ok = await store.repairSongArtImage(
                imageID: target.imageId,
                songID: target.songId,
                isPortrait: target.isPortrait,
                note: clean
            )
            if ok {
                onDismiss()
            }
        }
    }
}
