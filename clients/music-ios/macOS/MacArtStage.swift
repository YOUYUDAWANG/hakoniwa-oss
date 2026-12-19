import AppKit
import Nuke
import NukeUI
import SwiftUI

/// Hakoniwa "画室听歌 · 浮字留景" native macOS Song Art Stage.
///
/// Key UX pillars ported 1:1 from Hakoniwa's web song-art experience:
/// 1. Full-bleed living artwork canvas with optical crossfade, subtle Ken Burns drift,
///    same-hue wide-feathered scrim, art-matched ZH/JP serif vs sans typography, and 3 postures
///    (侧栏 / 纵排诗笺 / 展廊纯赏).
/// 2. True Zen immersion (3.5s idle fade) + edge-only selective wake-up (top 72pt / bottom 128pt);
///    moving the mouse across the painting center NEVER flashes controls.
/// 3. Single unified frameless bottom Vinyl Pod (`唱机舱`) with symmetric centered transport and
///    right-aligned Song Art Capsule (`‹ 1/N ›` See + `🎲` Idea + `✏️ 画` Draw), plus 1-click `曲库` toggle.
/// 4. Frameless floating typography overlays (`MacArtSeeDrawer`, `MacArtDrawDrawer`, `MacArtIdeaDrawer`,
///    `MacArtRulesDrawer`) and single-layer Quick Look lightbox (`MacArtQuickLookOverlay`) — zero modal sheets
///    blocking the painting, zero confirmation alerts, non-blocking live queue.
struct MacArtStage: View {
    let store: YinqiStore
    @Bindable var desktop: MacDesktopController
    let song: Song
    var onNavigate: ((MacDetailRoute) -> Void)? = nil
    var onOpenGallery: (() -> Void)? = nil
    var onReturnToLibrary: (() -> Void)? = nil

    @Environment(\.accessibilityReduceMotion) private var reduceMotion

    // Selection, carry-over & presentation state
    @State private var selection: Int?
    @State private var pendingGalleryArtID: Int?
    @State private var carriedArt: SongArtImage?
    @State private var activeSceneNo: Int?
    @State private var manualSideFlipByArtID: [Int: Bool] = [:]
    @State private var artHiddenByUser = false

    // Frameless drawers & overlays
    @State private var drawerMode: MacArtDrawerMode = .none
    @State private var drawExpandQueueOnAppear = false
    @State private var drawerEscapeStepToken = 0
    @State private var showingQuickLook = false
    @State private var quickLookID: Int?
    @State private var quickLookEscapeStepToken = 0
    @State private var showingQueueDrawer = false
    @State private var showingStoryboard = false
    @State private var showingLyricsPicker = false
    @State private var volumePopoverOpen = false
    @State private var volumeDraft: Double = 1.0

    // Direct framing crop
    @State private var crop: ArtCropTransform?
    @State private var cropAnchor: ArtCropTransform?
    @State private var cropTargetArtID: Int?
    @State private var storyInputActive = false

    // Edge-only selective reveal + Zen immersion
    @State private var immersed = false
    @State private var zenPinned = false
    @State private var revealTop = false
    @State private var revealBottom = false
    @State private var pointerInTop = false
    @State private var pointerInBottom = false
    @State private var idleToken = 0
    @State private var topLeaveTask: Task<Void, Never>?
    @State private var bottomLeaveTask: Task<Void, Never>?

    // Image loading & living-canvas drift
    @State private var retry = 0
    @State private var frame: NSImage?
    @State private var displayedImageID: Int?
    @State private var previousFrame: NSImage?
    @State private var frameToken: String = ""
    @State private var failed = false
    @State private var visualProfile: SongArtVisualProfile = .fallback
    @State private var kenBurnsExpanded = false

    private static let topHotzoneHeight: CGFloat = 72
    private static let bottomHotzoneHeight: CGFloat = 128
    private static let idleDelayMs: Int = 3500
    private static let edgeLeaveDelayMs: Int = 240

    private var layout: SongArtPresentationLayout { store.preferredArtPresentationLayout }

    private var effectiveLyricStyle: ArtLyricStyle {
        desktop.artOnly ? .pureArt : store.preferredArtLyricStyle
    }

    private var works: [SongArtImage] {
        guard store.currentSongArtSongID == song.id else { return [] }
        return YinqiStore.prioritizingCover(
            store.songArtCoverID(forLandscape: true),
            in: store.songArtImages(forLandscape: true)
        )
    }

    private var current: SongArtImage? {
        works.first { $0.id == selection } ?? works.first
    }

    private var ambientFallback: SongArtImage? {
        guard store.currentSongArtSongID == song.id, works.isEmpty else { return nil }
        return store.albumAmbientArt(forLandscape: true)
    }

    private var effectiveDisplayedArt: SongArtImage? {
        guard !artHiddenByUser else { return nil }
        return current ?? ambientFallback ?? carriedArt
    }

    private var isCarryingPrevSong: Bool {
        !artHiddenByUser && works.isEmpty && ambientFallback == nil && carriedArt != nil
    }

    private var story: SongArtStory? {
        guard !artHiddenByUser, song.id == store.currentSongArtSongID else { return nil }
        return store.activeStory(forLandscape: true)
    }

    private var scene: SongArtStoryScene? {
        guard let story else { return nil }
        if let activeSceneNo,
           let matched = story.sortedScenes.first(where: { $0.sceneNo == activeSceneNo && $0.isReady }) {
            return matched
        }
        return story.sortedScenes.first(where: \.isReady) ?? story.sortedScenes.first
    }

    private var path: String? {
        scene?.url ?? effectiveDisplayedArt?.url
    }

    private var activeCrop: ArtCropTransform {
        if let crop { return crop }
        return scene == nil ? store.artCropTransform(for: effectiveDisplayedArt?.id ?? -1) : .identity
    }

    private var activeQueueItems: [SongArtQueueItem] {
        store.queueItems(forSongID: song.id)
    }

    private var activeQueueCount: Int {
        let summed = activeQueueItems.reduce(0) { $0 + max(1, $1.count) }
        if store.currentSongArtSongID == song.id {
            return max(store.currentSongArtActiveJobs, summed)
        }
        return summed
    }

    private var portraitArtCount: Int {
        guard store.currentSongArtSongID == song.id else { return 0 }
        return store.currentPortraitSongArtImages.count
    }

    private var isFrameSynced: Bool {
        guard !failed, frame != nil else { return false }
        if story != nil { return true }
        guard let targetID = effectiveDisplayedArt?.id else { return false }
        return displayedImageID == targetID
    }

    private var autoQuietOnLeft: Bool {
        // 故事模式下按当前分幕画面的实时视觉分析选侧，不误用单图的 lyricSide
        if story == nil, let hint = effectiveDisplayedArt?.lyricSide?.lowercased() {
            if hint == "left" { return true }
            if hint == "right" { return false }
        }
        return visualProfile.quietPenalty(for: .midLeading) < visualProfile.quietPenalty(for: .midTrailing)
    }

    private var quietOnLeft: Bool {
        let key = effectiveDisplayedArt?.id ?? 0
        if let flipped = manualSideFlipByArtID[key], flipped {
            return !autoQuietOnLeft
        }
        return autoQuietOnLeft
    }

    private var isAdjustingCrop: Bool { crop != nil }

    private var isAnyOverlayBlockingZen: Bool {
        drawerMode.isOpen || showingQuickLook || showingQueueDrawer || isAdjustingCrop || storyInputActive || volumePopoverOpen || failed
    }

    /// 唯一驱动 3.5s 静息纯赏的响应式条件：任何阻塞态解除或首图加载完毕后自动重新起表，绝不永久卡死
    private var canAutoImmerse: Bool {
        store.player.wantsPlayback
            && frame != nil
            && !immersed
            && !zenPinned
            && !isAnyOverlayBlockingZen
            && !revealTop
            && !revealBottom
            && !NSWorkspace.shared.isVoiceOverEnabled
    }

    private func syncDesktopOverlayFlags() {
        desktop.hasActiveArtOverlay = drawerMode.isOpen || showingQuickLook || showingQueueDrawer || isAdjustingCrop
        desktop.isArtQuickLookOpen = showingQuickLook
        desktop.isArtQueueDrawerOpen = showingQueueDrawer
        desktop.isArtModalBlockingShortcuts = drawerMode.isOpen || showingQuickLook || isAdjustingCrop || storyInputActive || volumePopoverOpen
    }

    private func flipLyricSideWithFeedback() {
        guard layout != .gallery else { return }
        let key = effectiveDisplayedArt?.id ?? 0
        withAnimation(reduceMotion ? nil : .easeInOut(duration: 0.24)) {
            manualSideFlipByArtID[key] = !(manualSideFlipByArtID[key] ?? false)
        }
        store.showToast(quietOnLeft ? "歌词已移至左侧" : "歌词已移至右侧")
    }

    private func toggleStageLyricsWithFeedback() {
        withAnimation(reduceMotion ? nil : .easeOut(duration: 0.18)) {
            desktop.artOnly.toggle()
        }
        store.showToast(desktop.artOnly ? "已隐藏歌词" : "已显示歌词")
    }

    private var allowsStageSingleKeyShortcuts: Bool {
        !drawerMode.isOpen
            && !showingQuickLook
            && !isAdjustingCrop
            && !storyInputActive
            && !volumePopoverOpen
            && !MacKeyboardShortcutPolicy.isTextInputResponder(NSApp.keyWindow?.firstResponder)
    }

    static func podIsCompact(forWidth width: CGFloat) -> Bool {
        width < 980
    }

    private var showTopBar: Bool {
        if isAdjustingCrop || showingQuickLook { return false }
        if !immersed { return true }
        return revealTop
    }

    private var showBottomPod: Bool {
        if isAdjustingCrop || showingQuickLook { return false }
        if drawerMode.isOpen { return true }
        if !immersed { return true }
        return revealBottom
    }

    private var showImmersedAmbient: Bool {
        frame != nil && immersed && !isAdjustingCrop && !showingQuickLook && !drawerMode.isOpen
    }

    private var useSerifTypography: Bool {
        Self.isSerifArtStyle(styleKey: effectiveDisplayedArt?.styleKey)
    }

    private var isJapaneseLyrics: Bool {
        let items = store.currentLyricsSongID == song.id ? store.currentLyricItems : []
        for item in items {
            if let text = item.lineText, Self.hasKana(text) { return true }
        }
        return Self.hasKana(song.title) || Self.hasKana(song.artist)
    }

    private var hasPlayableLyrics: Bool {
        guard store.currentLyricsSongID == song.id else { return false }
        return store.currentLyricItems.contains(where: \.isPlayableLine)
    }

    static func advance(_ id: Int?, by delta: Int, in ids: [Int]) -> Int? {
        guard let first = ids.first else { return nil }
        let index = ids.firstIndex(of: id ?? first) ?? 0
        return ids[(index + ids.count + delta % ids.count) % ids.count]
    }

    private static let serifStyleKeys: Set<String> = [
        "oil", "impasto", "pissarro", "bonnard", "pastel", "oilpastel",
        "pencil", "signac", "shinhanga", "monotype",
        "nihonga", "watercolor", "gouache", "aquatint", "mineral",
        "cyanotype", "fechin", "croquis", "papercut"
    ]

    static func isSerifArtStyle(styleKey: String?) -> Bool {
        guard let key = styleKey?.trimmingCharacters(in: .whitespacesAndNewlines).lowercased(), !key.isEmpty else {
            return false
        }
        return serifStyleKeys.contains(key)
    }

    static func hasKana(_ text: String) -> Bool {
        text.unicodeScalars.contains { s in
            (0x3040...0x309F).contains(s.value) || (0x30A0...0x30FF).contains(s.value)
        }
    }

    private func step(_ delta: Int) {
        if let story, let scene {
            let ready = story.sortedScenes.filter(\.isReady)
            if let next = Self.advance(scene.sceneNo, by: delta, in: ready.map(\.sceneNo)) {
                activeSceneNo = next
            }
            return
        }
        guard works.count > 1 else { return }
        selection = Self.advance(current?.id, by: delta, in: works.map(\.id))
    }

    private func scheduleIdleZen() {
        idleToken &+= 1
    }

    private func toggleZenImmersion() {
        guard frame != nil, !isAnyOverlayBlockingZen else { return }
        withAnimation(reduceMotion ? nil : .easeOut(duration: 0.34)) {
            if immersed {
                immersed = false
                zenPinned = true
                revealTop = false
                revealBottom = false
            } else {
                immersed = true
                zenPinned = false
                revealTop = false
                revealBottom = false
            }
        }
    }

    /// Cycle Hakoniwa's 3 signature widescreen postures: 侧栏 → 纵排诗笺 → 展廊纯赏.
    private func cycleHakoniwaPosture() {
        withAnimation(reduceMotion ? nil : .easeInOut(duration: 0.24)) {
            desktop.artOnly = false
            if layout == .gallery {
                store.preferredArtPresentationLayout = .cinema
                store.preferredArtLyricStyle = .caption
                store.showToast("舞台版式：侧栏")
            } else if effectiveLyricStyle == .caption {
                store.preferredArtPresentationLayout = .cinema
                store.preferredArtLyricStyle = .vertical
                store.showToast("舞台版式：纵排诗笺")
            } else {
                store.preferredArtPresentationLayout = .gallery
                store.preferredArtLyricStyle = .caption
                store.showToast("舞台版式：展廊纯赏")
            }
        }
    }

    private var postureLabel: String {
        if layout == .gallery { return "展廊纯赏" }
        if layout == .split { return "杂志双幕" }
        return effectiveLyricStyle == .vertical ? "纵排诗笺" : (effectiveLyricStyle == .pureArt ? "纯赏画" : "侧栏")
    }

    private func handlePointerLocation(_ location: CGPoint, in size: CGSize) {
        guard size.height > 200, !drawerMode.isOpen, !showingQuickLook, !isAdjustingCrop else { return }
        let inTop = location.y <= Self.topHotzoneHeight
        let inBottom = location.y >= (size.height - Self.bottomHotzoneHeight)

        if inTop {
            if !pointerInTop {
                pointerInTop = true
                topLeaveTask?.cancel()
                topLeaveTask = nil
                if !revealTop {
                    withAnimation(reduceMotion ? nil : .easeOut(duration: 0.18)) { revealTop = true }
                }
            }
        } else if pointerInTop || (revealTop && topLeaveTask == nil) {
            if pointerInTop { pointerInTop = false }
            topLeaveTask?.cancel()
            topLeaveTask = Task {
                try? await Task.sleep(for: .milliseconds(Self.edgeLeaveDelayMs))
                guard !Task.isCancelled else { return }
                await MainActor.run {
                    topLeaveTask = nil
                    withAnimation(reduceMotion ? nil : .easeOut(duration: 0.22)) { revealTop = false }
                    scheduleIdleZen()
                }
            }
        }

        if inBottom {
            if !pointerInBottom {
                pointerInBottom = true
                bottomLeaveTask?.cancel()
                bottomLeaveTask = nil
                if !revealBottom {
                    withAnimation(reduceMotion ? nil : .easeOut(duration: 0.18)) { revealBottom = true }
                }
            }
        } else if (pointerInBottom || (revealBottom && bottomLeaveTask == nil)) && !drawerMode.isOpen {
            if pointerInBottom { pointerInBottom = false }
            bottomLeaveTask?.cancel()
            bottomLeaveTask = Task {
                try? await Task.sleep(for: .milliseconds(Self.edgeLeaveDelayMs))
                guard !Task.isCancelled else { return }
                await MainActor.run {
                    bottomLeaveTask = nil
                    withAnimation(reduceMotion ? nil : .easeOut(duration: 0.22)) { revealBottom = false }
                    scheduleIdleZen()
                }
            }
        }
    }

    private func applyPendingGallerySelectionIfPresent() {
        guard let wantedID = pendingGalleryArtID else { return }
        if works.contains(where: { $0.id == wantedID }) {
            store.selectActiveStory(nil, forSong: song.id)
            selection = wantedID
            artHiddenByUser = false
            pendingGalleryArtID = nil
        }
    }

    private func handleStageShortcutCommand(_ command: MacArtStageShortcutCommand) {
        switch command {
        case .toggleQueueDrawer:
            guard !drawerMode.isOpen, !showingQuickLook, !isAdjustingCrop, !storyInputActive, !volumePopoverOpen else { return }
            withAnimation(.easeOut(duration: 0.18)) {
                showingQueueDrawer.toggle()
            }
        case .stepArt(let delta):
            guard allowsStageSingleKeyShortcuts, !showingQueueDrawer else { return }
            step(delta)
        case .cyclePosture:
            guard allowsStageSingleKeyShortcuts, !showingQueueDrawer else { return }
            cycleHakoniwaPosture()
        case .toggleZen:
            guard allowsStageSingleKeyShortcuts, !showingQueueDrawer else { return }
            toggleZenImmersion()
        case .flipLyricSide:
            guard allowsStageSingleKeyShortcuts, !showingQueueDrawer else { return }
            flipLyricSideWithFeedback()
        case .toggleStageLyrics:
            guard allowsStageSingleKeyShortcuts, !showingQueueDrawer else { return }
            toggleStageLyricsWithFeedback()
        }
    }

    var body: some View {
        stageWithOverlayHandlers
        .onChange(of: desktop.artStageShortcutToken) { _, _ in
            if let command = desktop.artStageShortcutCommand {
                handleStageShortcutCommand(command)
            }
        }
        .onChange(of: store.player.wantsPlayback) { _, playing in
            if playing {
                scheduleIdleZen()
                if !reduceMotion { kenBurnsExpanded = true }
            } else {
                kenBurnsExpanded = false
            }
        }
        .task(id: "\(canAutoImmerse)-\(idleToken)") {
            guard canAutoImmerse else { return }
            try? await Task.sleep(for: .milliseconds(Self.idleDelayMs))
            guard !Task.isCancelled, canAutoImmerse else { return }
            withAnimation(reduceMotion ? nil : .easeOut(duration: 0.42)) {
                immersed = true
            }
        }
        .onDisappear {
            topLeaveTask?.cancel()
            bottomLeaveTask?.cancel()
            topLeaveTask = nil
            bottomLeaveTask = nil
            desktop.hasActiveArtOverlay = false
            desktop.isArtQuickLookOpen = false
            desktop.isArtModalBlockingShortcuts = false
            desktop.isArtQueueDrawerOpen = false
            desktop.artControlsHidden = false
            desktop.artOnly = false
        }
        .sheet(isPresented: $showingStoryboard) {
            MacStoryboardSheet(
                song: song,
                store: store,
                initialStoryID: story?.id,
                onJumpToScene: { storyID, sceneNo in
                    store.selectActiveStory(storyID, forSong: song.id)
                    activeSceneNo = sceneNo
                }
            )
        }
        .sheet(isPresented: $showingLyricsPicker) {
            MacLyricsCandidateSheet(store: store, song: song)
                .frame(width: 460, height: 500)
        }
    }

    private var stageWithOverlayHandlers: some View {
        stageWithDataSync
        .onChange(of: drawerMode) { _, mode in
            syncDesktopOverlayFlags()
            if !mode.isDraw { drawExpandQueueOnAppear = false }
            if !mode.isOpen { scheduleIdleZen() }
        }
        .onChange(of: showingQuickLook) { _, open in
            syncDesktopOverlayFlags()
            if !open { scheduleIdleZen() }
        }
        .onChange(of: showingQueueDrawer) { _, open in
            syncDesktopOverlayFlags()
            if !open { scheduleIdleZen() }
        }
        .onChange(of: isAdjustingCrop) { _, open in
            syncDesktopOverlayFlags()
            if !open { scheduleIdleZen() }
        }
        .onChange(of: storyInputActive) { _, _ in
            syncDesktopOverlayFlags()
        }
        .onChange(of: volumePopoverOpen) { _, _ in
            syncDesktopOverlayFlags()
        }
    }

    private var stageWithDataSync: some View {
        stageWithStoryReset
        .onAppear {
            volumeDraft = Double(store.player.userVolume)
            if let pending = desktop.consumePendingOpenArtDrawer() {
                drawerMode = pending
            }
            if let initialID = desktop.consumePendingArtImageID() {
                pendingGalleryArtID = initialID
                applyPendingGallerySelectionIfPresent()
            }
            scheduleIdleZen()
            if store.player.wantsPlayback && !reduceMotion {
                kenBurnsExpanded = true
            }
        }
        .onChange(of: desktop.pendingOpenArtDrawerToken) { _, _ in
            if let pending = desktop.consumePendingOpenArtDrawer() {
                withAnimation(reduceMotion ? nil : .easeOut(duration: 0.18)) {
                    drawerMode = pending
                }
            }
        }
        .onChange(of: desktop.pendingArtImageToken) { _, _ in
            if let initialID = desktop.consumePendingArtImageID() {
                pendingGalleryArtID = initialID
                applyPendingGallerySelectionIfPresent()
            }
        }
        .onChange(of: current?.id) { _, _ in
            if let cur = current {
                carriedArt = cur
                artHiddenByUser = false
            }
        }
        .onChange(of: works.map(\.id)) { _, _ in
            applyPendingGallerySelectionIfPresent()
            if let cur = current {
                carriedArt = cur
                artHiddenByUser = false
            }
        }
        .onChange(of: song.id) { _, _ in
            // 切歌保留 carriedArt、immersed 以及进行中的 Draw/Rules 抽屉，绝不闪回或清空草稿
            activeSceneNo = nil
            selection = nil
            artHiddenByUser = false
            storyInputActive = false
            crop = nil
            cropTargetArtID = nil
            if drawerMode.isSee || drawerMode.isIdea { drawerMode = .none }
            showingQuickLook = false
            if let initialID = desktop.consumePendingArtImageID() {
                pendingGalleryArtID = initialID
                applyPendingGallerySelectionIfPresent()
            }
        }
        .onChange(of: story == nil || drawerMode.isOpen) { _, hidden in
            if hidden && storyInputActive {
                storyInputActive = false
            }
        }
        .onChange(of: desktop.artStep) { old, new in
            step(new - old)
        }
        .onChange(of: desktop.dismissArtOverlayToken) { _, _ in
            _ = dismissTopOverlay()
        }
    }

    private var stageWithStoryReset: some View {
        stageRoot
            .onChange(of: story?.id) { _, _ in
                activeSceneNo = nil
            }
    }

    private var stageRoot: some View {
        GeometryReader { geo in
            ZStack {
                if let frame {
                    stageCanvas(frame, size: geo.size)
                        .overlay {
                            if isAdjustingCrop {
                                stageCropInteractiveLayer(canvasSize: geo.size)
                            }
                        }
                } else if store.isLoadingSongArt || (path != nil && !failed) {
                    loadingStateView
                } else {
                    editorialEmptyStateView
                }

                if drawerMode.isSee {
                    LinearGradient(
                        stops: [
                            .init(color: .clear, location: 0.44),
                            .init(color: Color(red: 12 / 255, green: 10 / 255, blue: 14 / 255).opacity(0.62), location: 0.72),
                            .init(color: Color(red: 12 / 255, green: 10 / 255, blue: 14 / 255).opacity(0.88), location: 1.0)
                        ],
                        startPoint: .top,
                        endPoint: .bottom
                    )
                    .allowsHitTesting(false)
                    .transition(.opacity)
                } else if drawerMode.isDraw || drawerMode.isRules || drawerMode.isIdea {
                    // Authentic Hakoniwa frameless darkroom veil (`space-music.css:1519`):
                    // Wide feather-soft radial scrim directly over the artwork — zero black box card, zero blur lag!
                    RadialGradient(
                        stops: [
                            .init(color: Color(red: 12 / 255, green: 10 / 255, blue: 14 / 255).opacity(0.93), location: 0.0),
                            .init(color: Color(red: 12 / 255, green: 10 / 255, blue: 14 / 255).opacity(0.78), location: 0.46),
                            .init(color: Color(red: 12 / 255, green: 10 / 255, blue: 14 / 255).opacity(0.38), location: 0.72),
                            .init(color: .clear, location: 1.0)
                        ],
                        center: UnitPoint(x: 0.94, y: 0.76),
                        startRadius: 40,
                        endRadius: max(geo.size.width * 0.76, 760)
                    )
                    .allowsHitTesting(false)
                    .transition(.opacity)
                }

                if failed {
                    VStack(spacing: 12) {
                        Image(systemName: "photo.badge.exclamationmark")
                            .font(.system(size: 28))
                            .foregroundStyle(.white.opacity(0.75))
                        Text("曲绘图片加载失败")
                            .font(.system(size: 13.5, weight: .medium))
                            .foregroundStyle(.white.opacity(0.82))
                        MacArtSolidCTA(title: "重试加载", compact: true) { retry += 1 }
                    }
                    .padding(24)
                    .background(Color(red: 20 / 255, green: 19 / 255, blue: 18 / 255).opacity(0.84), in: RoundedRectangle(cornerRadius: 16, style: .continuous))
                }

                if showImmersedAmbient && layout != .gallery && !revealTop {
                    MacArtEditorialColophon(
                        song: song,
                        formLabel: effectiveDisplayedArt?.formLabel,
                        styleLabel: effectiveDisplayedArt?.styleLabel,
                        storyTitle: story?.storyTitle,
                        profile: visualProfile,
                        quietOnLeft: quietOnLeft,
                        useSerif: useSerifTypography,
                        isJapanese: isJapaneseLyrics,
                        wantsPlayback: store.player.wantsPlayback
                    )
                    .transition(.opacity)
                }

                if showImmersedAmbient && !revealBottom {
                    VStack {
                        Spacer()
                        MacArtImmersedHairlineBar(store: store)
                    }
                    .ignoresSafeArea()
                    .allowsHitTesting(false)
                    .transition(.opacity)
                }

                if drawerMode.isOpen || showingQueueDrawer {
                    Color.clear
                        .contentShape(Rectangle())
                        .onTapGesture {
                            withAnimation(reduceMotion ? nil : .easeOut(duration: 0.16)) {
                                drawerMode = .none
                                showingQueueDrawer = false
                            }
                        }
                }

                stageChromeOverlay(size: geo.size)

                if showingQueueDrawer {
                    stageQueueDrawer
                        .transition(.move(edge: .trailing).combined(with: .opacity))
                        .zIndex(25)
                }

                if showingQuickLook {
                    MacArtQuickLookOverlay(
                        store: store,
                        song: song,
                        works: works,
                        selectedID: $quickLookID,
                        escapeStepToken: quickLookEscapeStepToken,
                        shortcutCommand: desktop.quickLookShortcutCommand,
                        shortcutCommandToken: desktop.quickLookShortcutToken,
                        onDrawMore: { art in
                            let key = art?.styleKey
                            let label: String? = key.map {
                                art?.styleLabel ?? SongArtStyleFamily.label(forKey: $0, in: store.songArtSettings?.styleCatalog ?? [])
                            }
                            withAnimation(reduceMotion ? nil : .easeOut(duration: 0.18)) {
                                drawerMode = .draw(inheritedStyleKey: key, inheritedStyleLabel: label)
                            }
                        },
                        onDismiss: {
                            if let qid = quickLookID, works.contains(where: { $0.id == qid }) {
                                selection = qid
                            }
                            withAnimation(reduceMotion ? nil : .easeOut(duration: 0.14)) {
                                showingQuickLook = false
                            }
                        }
                    )
                    .transition(.opacity)
                    .zIndex(40)
                }
            }
            .frame(width: geo.size.width, height: geo.size.height)
            .contentShape(Rectangle())
            .onContinuousHover { phase in
                switch phase {
                case .active(let pt):
                    handlePointerLocation(pt, in: geo.size)
                case .ended:
                    pointerInTop = false
                    pointerInBottom = false
                    topLeaveTask?.cancel()
                    bottomLeaveTask?.cancel()
                    topLeaveTask = nil
                    bottomLeaveTask = nil
                    withAnimation(reduceMotion ? nil : .easeOut(duration: 0.24)) {
                        revealTop = false
                        if !drawerMode.isOpen { revealBottom = false }
                    }
                }
            }
            .onTapGesture(count: 2) {
                if !isAnyOverlayBlockingZen {
                    toggleZenImmersion()
                }
            }
            .task(id: "\(path ?? "")-\(retry)-\(Int((activeCrop.scale * 100).rounded()))-\(Int((activeCrop.offsetX * 100).rounded()))-\(Int((activeCrop.offsetY * 100).rounded()))") {
                await loadArtwork(size: geo.size)
            }
        }
    }

    private var stageQueueDrawer: some View {
        HStack(spacing: 0) {
            Spacer()
            VStack(alignment: .leading, spacing: 0) {
                HStack {
                    Text("播放队列")
                        .font(.system(size: 14, weight: .bold))
                        .foregroundStyle(MacArtFloatTokens.ink)
                    Spacer()
                    Button {
                        withAnimation(.easeOut(duration: 0.16)) { showingQueueDrawer = false }
                    } label: {
                        Image(systemName: "xmark")
                            .font(.system(size: 12, weight: .semibold))
                            .foregroundStyle(MacArtFloatTokens.ink.opacity(0.76))
                            .frame(width: 26, height: 26)
                    }
                    .buttonStyle(.plain)
                }
                .padding(.horizontal, 16)
                .padding(.top, 18)
                .padding(.bottom, 10)

                Rectangle().fill(Color.white.opacity(0.10)).frame(height: 0.5)

                MacQueueListBody(
                    store: store,
                    onNavigate: { route in
                        showingQueueDrawer = false
                        onNavigate?(route)
                    },
                    onDark: true
                )
            }
            .frame(width: 316)
            .frame(maxHeight: .infinity)
            .background(Color(red: 18 / 255, green: 17 / 255, blue: 16 / 255).opacity(0.84))
            .overlay(alignment: .leading) {
                Rectangle().fill(Color.white.opacity(0.12)).frame(width: 0.5)
            }
        }
    }

    @discardableResult
    private func dismissTopOverlay() -> Bool {
        if showingQuickLook {
            quickLookEscapeStepToken &+= 1
            return true
        }
        if isAdjustingCrop {
            crop = nil
            cropTargetArtID = nil
            return true
        }
        if drawerMode.isSee || drawerMode.isDraw || drawerMode.isRules {
            drawerEscapeStepToken &+= 1
            return true
        }
        if drawerMode.isIdea {
            withAnimation(.easeOut(duration: 0.16)) { drawerMode = .none }
            return true
        }
        if showingQueueDrawer {
            withAnimation(.easeOut(duration: 0.16)) { showingQueueDrawer = false }
            return true
        }
        return false
    }

    // MARK: - 3 Hakoniwa Stage Presentation Postures

    @ViewBuilder
    private func stageCanvas(_ image: NSImage, size: CGSize) -> some View {
        let effectiveLayout: SongArtPresentationLayout = isAdjustingCrop ? .cinema : layout
        switch effectiveLayout {
        case .cinema:
            cinemaCanvas(image, size: size)
        case .gallery:
            galleryMatCanvas(image, size: size)
        case .split:
            editorialSplitCanvas(image, size: size)
        }
    }

    /// 1. 侧栏 / 纵排诗笺 (Cinema Living Canvas):
    /// Full-bleed crossfade + gentle 38s Ken Burns drift + adaptive bright-sky contrast protection + warm-white art-matched lyrics.
    static func lyricScrimOpacities(forZoneLuma luma: Double) -> (inner: Double, mid: Double) {
        // 亮色天空/水彩背景（如 luma >= 0.56）自动加深局部暖炭柔晕，确保白字达到 WCAG AA (≥ 4.5:1) 而绝不整图压暗
        if luma >= 0.72 { return (0.72, 0.52) }
        if luma >= 0.56 { return (0.60, 0.42) }
        if luma >= 0.42 { return (0.42, 0.28) }
        return (0.28, 0.20)
    }

    private func cinemaCanvas(_ image: NSImage, size: CGSize) -> some View {
        let leading = quietOnLeft
        let tint = store.player.artworkPalette.accentTint
        let hideLyricsForDrawer = drawerMode.isOpen || isAdjustingCrop || effectiveLyricStyle == .pureArt
        let lyricMetrics = visualProfile.metrics(for: leading ? .midLeading : .midTrailing)
        let scrim = Self.lyricScrimOpacities(forZoneLuma: lyricMetrics.luma)
        let isBrightZone = lyricMetrics.luma >= 0.56

        return ZStack {
            crossfadingFullBleedImage(image, canvasSize: size, allowLivingDrift: true)

            if !hideLyricsForDrawer && hasPlayableLyrics {
                // Hakoniwa localized wide-feathered wash: adapts gently to bright skies without darkening the whole artwork
                RadialGradient(
                    stops: [
                        .init(color: isBrightZone ? Color(red: 14 / 255, green: 13 / 255, blue: 16 / 255).opacity(scrim.inner) : tint.opacity(scrim.inner), location: 0.0),
                        .init(color: Color(red: 16 / 255, green: 15 / 255, blue: 20 / 255).opacity(scrim.mid), location: 0.48),
                        .init(color: .clear, location: 1.0)
                    ],
                    center: UnitPoint(x: leading ? 0.18 : 0.82, y: 0.46),
                    startRadius: 24,
                    endRadius: max(size.width * 0.52, 500)
                )
                .allowsHitTesting(false)
                .transition(.opacity)

                if effectiveLyricStyle == .vertical {
                    MacArtLyricBlock(
                        store: store,
                        song: song,
                        style: .vertical,
                        ink: .warmWhite,
                        alignment: leading ? .leading : .trailing,
                        maxVerticalHeight: min(440, size.height * 0.58),
                        showSurroundingLines: true,
                        useSerif: useSerifTypography,
                        isJapanese: isJapaneseLyrics
                    )
                    .padding(.horizontal, max(44, size.width * 0.05))
                    .frame(width: size.width, height: size.height, alignment: leading ? .leading : .trailing)
                    .allowsHitTesting(false)
                    .transition(.opacity)
                } else {
                    MacArtLyricBlock(
                        store: store,
                        song: song,
                        style: .caption,
                        ink: .warmWhite,
                        alignment: leading ? .leading : .trailing,
                        maxVerticalHeight: 360,
                        showSurroundingLines: true,
                        useSerif: useSerifTypography,
                        isJapanese: isJapaneseLyrics
                    )
                    .frame(width: min(510, size.width * 0.36), alignment: leading ? .leading : .trailing)
                    .padding(.horizontal, max(46, size.width * 0.052))
                    .frame(width: size.width, height: size.height, alignment: leading ? .leading : .trailing)
                    .allowsHitTesting(false)
                    .transition(.opacity)
                }
            }
        }
        .frame(width: size.width, height: size.height)
        .clipped()
        .animation(reduceMotion ? nil : .easeOut(duration: 0.22), value: hideLyricsForDrawer)
    }

    /// 2. 展廊纯赏 (Gallery Mat):
    /// Artwork-derived darkroom matte wall + zero-crop framed artwork + museum Gallery Placard when immersed.
    private func galleryMatCanvas(_ image: NSImage, size: CGSize) -> some View {
        let topPad: CGFloat = 52
        let bottomReserve: CGFloat = 122
        let sidePad: CGFloat = max(52, min(112, size.width * 0.06))
        let maxArtHeight = max(220, size.height - topPad - bottomReserve)
        let maxArtWidth = max(320, size.width - sidePad * 2)
        let aspect = max(0.6, min(2.2, image.size.width / max(1, image.size.height)))
        let fittedWidth = min(maxArtWidth, maxArtHeight * aspect)
        let fittedHeight = fittedWidth / aspect
        let wallTint = store.player.artworkPalette.accentTint

        return ZStack {
            // Museum darkroom matte wall gently tinted by artwork
            Color(red: 20 / 255, green: 18 / 255, blue: 16 / 255)
                .overlay(wallTint.opacity(0.08))
                .ignoresSafeArea()

            VStack(spacing: 0) {
                Spacer(minLength: topPad)

                ZStack {
                    if let previousFrame {
                        Image(nsImage: previousFrame)
                            .resizable()
                            .scaledToFit()
                            .frame(width: fittedWidth, height: fittedHeight)
                    }
                    Image(nsImage: image)
                        .resizable()
                        .scaledToFit()
                        .frame(width: fittedWidth, height: fittedHeight)
                        .id(frameToken)
                        .transition(.opacity)
                }
                .clipShape(.rect(cornerRadius: 4, style: .continuous))
                .shadow(color: .black.opacity(0.48), radius: 36, y: 20)
                .animation(reduceMotion ? nil : .easeInOut(duration: 0.55), value: frameToken)

                Spacer(minLength: bottomReserve)
            }
            .frame(width: size.width, height: size.height)

            // Museum Gallery Placard (shown when bottom pod is hidden & no drawer open)
            if !showBottomPod && !drawerMode.isOpen {
                VStack {
                    Spacer()
                    HStack(alignment: .center, spacing: 24) {
                        VStack(alignment: .leading, spacing: 4) {
                            HStack(spacing: 8) {
                                Text(song.title)
                                    .font(MacArtStage.lyricFont(size: 15, weight: .semibold, serif: useSerifTypography, japanese: isJapaneseLyrics))
                                    .foregroundStyle(MacArtFloatTokens.ink.opacity(0.92))
                                    .lineLimit(1)
                                let artBadge = [effectiveDisplayedArt?.formLabel, effectiveDisplayedArt?.styleLabel]
                                    .compactMap { $0 }
                                    .filter { !$0.isEmpty }
                                    .joined(separator: " · ")
                                if !artBadge.isEmpty {
                                    Text(artBadge)
                                        .font(.system(size: 10.5, weight: .medium))
                                        .foregroundStyle(MacArtFloatTokens.ink.opacity(0.68))
                                        .padding(.horizontal, 8)
                                        .padding(.vertical, 2)
                                        .background(Color.white.opacity(0.08), in: Capsule())
                                }
                            }
                            let sub = [song.artist, song.album].filter { !$0.isEmpty && $0 != song.title }.joined(separator: " · ")
                            if !sub.isEmpty {
                                Text(sub)
                                    .font(.system(size: 12))
                                    .foregroundStyle(MacArtFloatTokens.ink.opacity(0.54))
                                    .lineLimit(1)
                            }
                        }

                        Spacer(minLength: 16)

                        if effectiveLyricStyle != .pureArt && hasPlayableLyrics {
                            MacArtLyricBlock(
                                store: store,
                                song: song,
                                style: .caption,
                                ink: .warmWhite,
                                alignment: .trailing,
                                maxVerticalHeight: 68,
                                showSurroundingLines: false,
                                compact: true,
                                useSerif: useSerifTypography,
                                isJapanese: isJapaneseLyrics
                            )
                            .frame(maxWidth: min(560, size.width * 0.52), alignment: .trailing)
                        }
                    }
                    .padding(.horizontal, sidePad)
                    .frame(height: 76)
                    .padding(.bottom, 22)
                }
                .allowsHitTesting(false)
                .transition(.opacity)
            }
        }
        .frame(width: size.width, height: size.height)
        .clipped()
    }

    /// 3. 杂志双幕 (Editorial Split — preserved for layout parity)
    private func editorialSplitCanvas(_ image: NSImage, size: CGSize) -> some View {
        let artWidth = effectiveLyricStyle == .pureArt ? size.width : (size.width * 0.58).rounded()
        let tint = store.player.artworkPalette.accentTint

        return ZStack(alignment: .leading) {
            Color(red: 16 / 255, green: 16 / 255, blue: 15 / 255)
                .overlay(
                    RadialGradient(
                        colors: [tint.opacity(0.22), .clear],
                        center: .topTrailing,
                        startRadius: 20,
                        endRadius: max(size.width, size.height) * 0.72
                    )
                )
                .ignoresSafeArea()

            HStack(spacing: 0) {
                crossfadingFullBleedImage(image, canvasSize: CGSize(width: artWidth, height: size.height), allowLivingDrift: false)
                    .frame(width: artWidth, height: size.height)
                    .clipped()
                    .overlay(alignment: .trailing) {
                        if effectiveLyricStyle != .pureArt {
                            LinearGradient(
                                colors: [.clear, Color(red: 16 / 255, green: 16 / 255, blue: 16 / 255).opacity(0.92)],
                                startPoint: .leading,
                                endPoint: .trailing
                            )
                            .frame(width: 72)
                            .allowsHitTesting(false)
                        }
                    }

                if effectiveLyricStyle != .pureArt && !drawerMode.isOpen {
                    VStack(alignment: .leading, spacing: 24) {
                        Spacer(minLength: 62)
                        VStack(alignment: .leading, spacing: 6) {
                            let eyebrow = [song.artist, song.album]
                                .map { $0.trimmingCharacters(in: .whitespacesAndNewlines) }
                                .filter { !$0.isEmpty && $0 != song.title }
                                .joined(separator: " · ")
                            if !eyebrow.isEmpty {
                                Text(eyebrow)
                                    .font(.system(size: 11.5, weight: .semibold))
                                    .foregroundStyle(.white.opacity(0.54))
                                    .lineLimit(1)
                            }
                            Text(song.title)
                                .font(MacArtStage.lyricFont(size: 22, weight: .bold, serif: useSerifTypography, japanese: isJapaneseLyrics))
                                .foregroundStyle(.white.opacity(0.95))
                                .lineLimit(2)
                            let splitArtMeta = [effectiveDisplayedArt?.formLabel, effectiveDisplayedArt?.styleLabel]
                                .compactMap { $0 }
                                .filter { !$0.isEmpty }
                                .joined(separator: " · ")
                            if !splitArtMeta.isEmpty {
                                Text(splitArtMeta)
                                    .font(.system(size: 11, weight: .medium))
                                    .foregroundStyle(MacArtFloatTokens.warmAmber)
                                    .padding(.top, 2)
                            }
                        }

                        Rectangle().fill(.white.opacity(0.12)).frame(width: 44, height: 1)

                        MacArtLyricBlock(
                            store: store,
                            song: song,
                            style: effectiveLyricStyle == .vertical ? .vertical : .caption,
                            ink: .warmWhite,
                            alignment: .leading,
                            maxVerticalHeight: min(360, size.height * 0.48),
                            showSurroundingLines: true,
                            useSerif: useSerifTypography,
                            isJapanese: isJapaneseLyrics
                        )
                        .frame(maxWidth: .infinity, alignment: .leading)

                        Spacer(minLength: 108)
                    }
                    .padding(.leading, 32)
                    .padding(.trailing, 42)
                    .frame(maxWidth: .infinity, maxHeight: .infinity, alignment: .leading)
                }
            }
        }
        .frame(width: size.width, height: size.height)
        .clipped()
    }

    private func crossfadingFullBleedImage(_ image: NSImage, canvasSize: CGSize, allowLivingDrift: Bool) -> some View {
        let bounds = activeCrop.layout(imageSize: image.size, canvasSize: canvasSize)
        let driftActive = allowLivingDrift && !reduceMotion && !isAdjustingCrop && !drawerMode.isOpen && !showingQuickLook && !showingQueueDrawer && store.player.wantsPlayback && activeCrop.isIdentity
        let driftScale: CGFloat = (driftActive && kenBurnsExpanded) ? 1.032 : (driftActive ? 1.014 : 1.0)
        let driftOffset = (driftActive && kenBurnsExpanded) ? CGSize(width: -6, height: -4) : .zero

        return ZStack {
            if let previousFrame {
                let prevBounds = activeCrop.layout(imageSize: previousFrame.size, canvasSize: canvasSize)
                Image(nsImage: previousFrame)
                    .resizable()
                    .frame(width: prevBounds.renderedSize.width, height: prevBounds.renderedSize.height)
                    .offset(prevBounds.offset)
            }
            Image(nsImage: image)
                .resizable()
                .frame(width: bounds.renderedSize.width, height: bounds.renderedSize.height)
                .offset(bounds.offset)
                .scaleEffect(driftScale)
                .offset(driftOffset)
                .id(frameToken)
                .transition(.opacity)
                .animation(
                    driftActive ? .easeInOut(duration: 38.0).repeatForever(autoreverses: true) : .easeOut(duration: 0.4),
                    value: kenBurnsExpanded
                )
        }
        .frame(width: canvasSize.width, height: canvasSize.height)
        .clipped()
        .animation(reduceMotion ? nil : .easeOut(duration: 0.78), value: frameToken)
    }

    // MARK: - Editorial Empty & Loading States

    private var loadingStateView: some View {
        ZStack {
            Color(red: 16 / 255, green: 16 / 255, blue: 15 / 255).ignoresSafeArea()
            VStack(spacing: 14) {
                ProgressView().controlSize(.regular)
                Text("正在铺开横屏曲绘…")
                    .font(.system(size: 12.5, weight: .medium))
                    .foregroundStyle(MacArtFloatTokens.ink.opacity(0.68))
            }
        }
    }

    private var editorialEmptyStateView: some View {
        ZStack {
            AmbientCoverBackdrop(
                artwork: store.player.backdropArtwork ?? store.player.artwork,
                palette: store.player.artworkPalette,
                moving: store.player.wantsPlayback && !reduceMotion,
                showArtwork: true,
                saturation: 0.80,
                dimTop: 0.36,
                dimMiddle: 0.42,
                dimBottom: 0.56
            )
            .ignoresSafeArea()
            .allowsHitTesting(false)

            VStack(spacing: 20) {
                CoverView(
                    coverID: song.resolvedCoverID,
                    pipeline: store.library.imagePipeline,
                    http: store.library.http,
                    size: 176,
                    cornerRadius: 16,
                    requestPixelSize: 480
                )
                .shadow(color: .black.opacity(0.45), radius: 28, y: 14)

                VStack(spacing: 6) {
                    Text(song.title)
                        .font(.system(size: 21, weight: .bold))
                        .foregroundStyle(MacArtFloatTokens.ink)
                        .lineLimit(1)
                    if !song.artist.isEmpty {
                        Text(song.artist)
                            .font(.system(size: 13.5))
                            .foregroundStyle(MacArtFloatTokens.ink.opacity(0.68))
                            .lineLimit(1)
                    }

                    if activeQueueCount > 0 {
                        HStack(spacing: 7) {
                            ProgressView().controlSize(.mini)
                            Text("正在为这首歌排画（\(activeQueueCount) 项进行中）")
                                .font(.system(size: 12.5, weight: .medium))
                                .foregroundStyle(MacArtFloatTokens.warmAmber)
                        }
                        .padding(.top, 4)
                    } else {
                        Text(store.currentSongArtRecentError ?? (store.player.network.isOnline ? "这首歌还没有横屏曲绘" : "离线时暂无缓存横屏曲绘"))
                            .font(.system(size: 13))
                            .foregroundStyle(MacArtFloatTokens.ink.opacity(0.66))
                            .padding(.top, 2)
                        if portraitArtCount > 0 {
                            Text("曲库中已有 \(portraitArtCount) 张手机竖屏曲绘（桌面画室仅展示横屏画幅）")
                                .font(.system(size: 11.5))
                                .foregroundStyle(MacArtFloatTokens.ink.opacity(0.48))
                        }
                    }
                }

                HStack(spacing: 12) {
                    MacArtSolidCTA(title: "画一张曲绘", systemImage: "pencil") {
                        withAnimation(reduceMotion ? nil : .easeOut(duration: 0.18)) {
                            drawerMode = .draw(inheritedStyleKey: nil, inheritedStyleLabel: nil)
                        }
                    }
                    MacArtFloatTextButton(title: "抽个灵感", systemImage: "dice", prominent: true, fontSize: 13) {
                        withAnimation(reduceMotion ? nil : .easeOut(duration: 0.18)) {
                            drawerMode = .idea(sourceImageID: nil)
                        }
                    }
                }
            }
            .padding(.bottom, 72)
            .opacity(drawerMode.isOpen ? 0.24 : 1.0)
            .animation(reduceMotion ? nil : .easeOut(duration: 0.20), value: drawerMode.isOpen)
        }
    }

    // MARK: - Edge-Revealed Top Bar + Floating Drawers + Single Frameless Vinyl Pod

    @ViewBuilder
    private func stageChromeOverlay(size: CGSize) -> some View {
        ZStack {
            // Subtle edge protection gradients (ONLY while top bar or bottom pod is visible, and never in Gallery)
            if layout != .gallery && !isAdjustingCrop {
                VStack(spacing: 0) {
                    LinearGradient(
                        colors: [Color(red: 14 / 255, green: 14 / 255, blue: 18 / 255).opacity(0.42), .clear],
                        startPoint: .top,
                        endPoint: .bottom
                    )
                    .frame(height: 92)
                    .opacity(showTopBar ? 1 : 0)

                    Spacer()

                    LinearGradient(
                        colors: [.clear, Color(red: 14 / 255, green: 14 / 255, blue: 18 / 255).opacity(0.58)],
                        startPoint: .top,
                        endPoint: .bottom
                    )
                    .frame(height: 156)
                    .opacity(showBottomPod && !drawerMode.isOpen ? 1 : 0)
                }
                .ignoresSafeArea()
                .allowsHitTesting(false)
            }

            VStack(spacing: 0) {
                // Top Whisper-Quiet Strip (Edge-revealed)
                if !isAdjustingCrop {
                    topWhisperBar
                        .opacity(showTopBar ? 1 : 0)
                        .allowsHitTesting(showTopBar)
                }

                Spacer(minLength: 0)

                // Direct Framing Crop Dock
                if let active = crop {
                    stageCropDock(activeCrop: active)
                        .padding(.bottom, 20)
                } else {
                    // Story Timeline Track (auto-hides when See/Draw/Idea drawer is open)
                    if let story, !drawerMode.isOpen {
                        HStack {
                            if quietOnLeft { Spacer() }
                            MacArtStoryTrackBar(
                                story: story,
                                activeScene: scene,
                                controlsVisible: showBottomPod,
                                store: store,
                                onJumpToScene: { target in
                                    activeSceneNo = target.sceneNo
                                },
                                onOpenStoryboard: { showingStoryboard = true },
                                onInteraction: { scheduleIdleZen() },
                                onInputActiveChanged: { active in storyInputActive = active }
                            )
                            if !quietOnLeft { Spacer() }
                        }
                        .padding(.horizontal, 28)
                        .padding(.bottom, 10)
                    }

                    // Floating Drawers (anchored cleanly above the Vinyl Pod with clear breathing room)
                    if drawerMode.isOpen {
                        drawerHost(viewport: size)
                            .padding(.bottom, 14)
                            .transition(.opacity.combined(with: .move(edge: .bottom)))
                    }

                    // Single Unified Frameless Bottom Vinyl Pod (`唱机舱`, responsive zero-overlap at 860pt+)
                    framelessVinylPod(width: size.width)
                        .opacity(showBottomPod ? 1 : 0)
                        .allowsHitTesting(showBottomPod)
                }
            }
        }
        .animation(reduceMotion ? nil : .easeOut(duration: 0.22), value: showTopBar)
        .animation(reduceMotion ? nil : .easeOut(duration: 0.22), value: showBottomPod)
        .animation(reduceMotion ? nil : .easeOut(duration: 0.18), value: drawerMode)
    }

    private var topWhisperBar: some View {
        HStack(spacing: 10) {
            HStack(spacing: 10) {
                MacArtFloatTextButton(title: "曲库", systemImage: "chevron.left", fontSize: 12.5) {
                    returnToLibrary()
                }
                .help("回到曲库 (Esc)")

                MacArtFloatTextButton(title: "曲绘画册", systemImage: "photo.on.rectangle.angled", muted: true, fontSize: 12) {
                    openGallery()
                }
            }
            .padding(.top, 10)

            // 仅在顶栏左右按钮组之间的空白间隙铺满 44pt 高度窗口拖拽条，绝不覆盖任何按钮或 Quick Look 关闭钮！
            MacWindowDragStrip()
                .frame(minWidth: 24, maxWidth: .infinity)
                .frame(height: 44)

            // Quick stage view switches (borderless floating typography)
            HStack(spacing: 2) {
                MacArtFloatTextButton(title: postureLabel, systemImage: "rectangle.3.group", muted: true, fontSize: 12) {
                    cycleHakoniwaPosture()
                }
                .help("切换舞台版式：侧栏 / 纵排诗笺 / 展廊纯赏\(desktop.shortcuts.hintSuffix(for: .musicStageLayout))")

                if layout != .gallery {
                    MacArtFloatTextButton(
                        title: desktop.artOnly ? "显示歌词" : "纯赏画",
                        selected: desktop.artOnly,
                        muted: !desktop.artOnly,
                        fontSize: 12
                    ) {
                        toggleStageLyricsWithFeedback()
                    }
                    .help("显示或隐藏歌词\(desktop.shortcuts.hintSuffix(for: .musicLyrics))")

                    MacArtFloatTextButton(title: "换侧", systemImage: "arrow.left.arrow.right", muted: true, fontSize: 12) {
                        flipLyricSideWithFeedback()
                    }
                    .help("歌词左右换侧\(desktop.shortcuts.hintSuffix(for: .musicLyricSide))")
                }

                MacArtFloatTextButton(
                    title: store.showLyricTranslation ? "译" : "无译",
                    selected: store.showLyricTranslation,
                    muted: !store.showLyricTranslation,
                    fontSize: 12
                ) {
                    withAnimation(.easeOut(duration: 0.16)) { store.showLyricTranslation.toggle() }
                    store.showToast(store.showLyricTranslation ? "已显示译文" : "已隐藏译文")
                }
                .help("显示/隐藏译文\(desktop.shortcuts.hintSuffix(for: .musicToggleSub))")

                MacArtFloatTextButton(title: "静赏", systemImage: "sparkles", muted: true, fontSize: 12) {
                    toggleZenImmersion()
                }
                .help("进入/退出静息纯赏 (\(desktop.shortcuts.displayLabel(for: .musicZen)) 或双击空白)")
            }
            .padding(.top, 10)
        }
        .padding(.horizontal, 22)
        .frame(height: 44)
    }

    @ViewBuilder
    private func drawerHost(viewport: CGSize) -> some View {
        switch drawerMode {
        case .none:
            EmptyView()
        case .see:
            HStack {
                Spacer(minLength: 0)
                MacArtSeeDrawer(
                    store: store,
                    song: song,
                    works: works,
                    current: effectiveDisplayedArt,
                    carryingPrevSong: isCarryingPrevSong,
                    isFrameSynced: isFrameSynced,
                    stories: store.stories(forLandscape: true),
                    activeStoryID: story?.id,
                    escapeStepToken: drawerEscapeStepToken,
                    onSelectArt: { art in
                        artHiddenByUser = false
                        store.selectActiveStory(nil, forSong: song.id)
                        selection = art.id
                    },
                    onPlayStory: { st in
                        artHiddenByUser = false
                        store.selectActiveStory(st.id, forSong: song.id)
                        drawerMode = .none
                    },
                    onOpenStoryboard: { st in
                        store.selectActiveStory(st.id, forSong: song.id)
                        drawerMode = .none
                        showingStoryboard = true
                    },
                    onInheritStyle: { key, label in
                        withAnimation(.easeOut(duration: 0.18)) {
                            drawerMode = .draw(inheritedStyleKey: key, inheritedStyleLabel: label)
                        }
                    },
                    onReplayIdea: { art in
                        withAnimation(.easeOut(duration: 0.18)) {
                            drawerMode = .idea(sourceImageID: art.id)
                        }
                    },
                    onOpenQuickLook: {
                        quickLookID = current?.id ?? works.first?.id
                        drawerMode = .none
                        withAnimation(.easeOut(duration: 0.16)) { showingQuickLook = true }
                    },
                    onStartCrop: { art in
                        drawerMode = .none
                        cropTargetArtID = art.id
                        crop = store.artCropTransform(for: art.id)
                    },
                    onHideArt: {
                        artHiddenByUser = true
                        drawerMode = .none
                    },
                    onOpenGallery: {
                        drawerMode = .none
                        openGallery()
                    },
                    onOpenRules: {
                        withAnimation(.easeOut(duration: 0.16)) { drawerMode = .rules }
                    },
                    onDismiss: {
                        withAnimation(.easeOut(duration: 0.16)) { drawerMode = .none }
                    }
                )
                Spacer(minLength: 0)
            }
        case .draw(let styleKey, let styleLabel):
            HStack {
                Spacer(minLength: 0)
                MacArtDrawDrawer(
                    store: store,
                    song: song,
                    works: works,
                    inheritedStyle: (styleKey != nil && styleLabel != nil) ? (styleKey!, styleLabel!) : nil,
                    initialSection: .main,
                    expandQueueOnAppear: drawExpandQueueOnAppear,
                    escapeStepToken: drawerEscapeStepToken,
                    onOpenRulesDone: nil,
                    onDismiss: {
                        withAnimation(.easeOut(duration: 0.16)) { drawerMode = .none }
                    }
                )
            }
            .padding(.trailing, 22)
        case .rules:
            HStack {
                Spacer(minLength: 0)
                MacArtDrawDrawer(
                    store: store,
                    song: song,
                    works: works,
                    inheritedStyle: nil,
                    initialSection: .rules,
                    expandQueueOnAppear: false,
                    escapeStepToken: drawerEscapeStepToken,
                    onOpenRulesDone: {
                        withAnimation(.easeOut(duration: 0.16)) { drawerMode = .none }
                    },
                    onDismiss: {
                        withAnimation(.easeOut(duration: 0.16)) { drawerMode = .none }
                    }
                )
            }
            .padding(.trailing, 22)
        case .idea(let sourceID):
            let src = sourceID.flatMap { id in works.first(where: { $0.id == id }) } ?? effectiveDisplayedArt
            HStack {
                Spacer(minLength: 0)
                MacArtIdeaDrawer(
                    store: store,
                    song: song,
                    sourceArt: src,
                    onDismiss: {
                        withAnimation(.easeOut(duration: 0.16)) { drawerMode = .none }
                    }
                )
            }
            .padding(.trailing, 24)
        }
    }

    // MARK: - Single Unified Frameless Bottom Vinyl Pod (`唱机舱`)

    private func framelessVinylPod(width: CGFloat) -> some View {
        let isStarred = store.isStarred(song)
        let shownArtCount = works.count
        let stageShowingArt = (effectiveDisplayedArt != nil || story != nil) && !artHiddenByUser
        let compactPod = Self.podIsCompact(forWidth: width)
        let currentPos: Int = {
            if let cur = current, let idx = works.firstIndex(where: { $0.id == cur.id }) {
                return idx + 1
            }
            return 1
        }()

        return VStack(spacing: 8) {
            // Top Row: True width-budgeted 3-column layout (zero overlap even at 860pt minWidth!)
            HStack(spacing: compactPod ? 8 : 14) {
                // Left Flank: Cover disc + Title/Artist + Heart + More Menu
                HStack(spacing: compactPod ? 8 : 11) {
                    CoverView(
                        coverID: song.resolvedCoverID,
                        pipeline: store.library.imagePipeline,
                        http: store.library.http,
                        size: compactPod ? 38 : 44,
                        cornerRadius: 8,
                        requestPixelSize: 128
                    )
                    .scaleEffect(store.player.wantsPlayback ? 1.02 : 1.0)
                    .offset(y: store.player.wantsPlayback ? -1 : 0)
                    .shadow(color: .black.opacity(0.42), radius: 10, y: 4)
                    .animation(.easeOut(duration: 0.28), value: store.player.wantsPlayback)

                    VStack(alignment: .leading, spacing: 2) {
                        Text(song.title)
                            .font(.system(size: compactPod ? 13 : 13.5, weight: .semibold))
                            .foregroundStyle(MacArtFloatTokens.ink)
                            .lineLimit(1)
                        Text(song.artist)
                            .font(.system(size: 11.5))
                            .foregroundStyle(MacArtFloatTokens.ink.opacity(0.68))
                            .lineLimit(1)
                    }
                    .frame(minWidth: 64, maxWidth: compactPod ? 132 : 188, alignment: .leading)
                    .shadow(color: .black.opacity(0.75), radius: 3, y: 1)

                    podIconButton(
                        isStarred ? "heart.fill" : "heart",
                        size: 14,
                        tint: isStarred ? MacArtFloatTokens.softRose : MacArtFloatTokens.ink.opacity(0.76),
                        help: isStarred ? "取消喜欢" : "喜欢"
                    ) {
                        store.toggleFavorite(song)
                    }

                    stageMoreMenu(includeFoldedTransport: compactPod)
                }
                .frame(maxWidth: .infinity, alignment: .leading)

                // Strictly Centered Transport Controls (folds shuffle/repeat/volume into `…` below 980pt)
                HStack(spacing: compactPod ? 10 : 14) {
                    if !compactPod {
                        podIconButton(
                            "shuffle",
                            size: 13,
                            active: store.player.shuffleEnabled,
                            help: store.player.shuffleEnabled ? "关闭随机播放" : "随机播放"
                        ) {
                            store.player.toggleShuffle()
                        }
                    }

                    podIconButton("backward.fill", size: 15, help: "上一首 (⌘←)") {
                        store.player.previous()
                    }

                    Button {
                        store.player.toggle()
                    } label: {
                        Image(systemName: store.player.wantsPlayback ? "pause.fill" : "play.fill")
                            .font(.system(size: 16, weight: .semibold))
                            .foregroundStyle(MacArtFloatTokens.onSolid)
                            .frame(width: 38, height: 38)
                            .background(MacArtFloatTokens.solidFill, in: Circle())
                            .shadow(color: .black.opacity(0.36), radius: 10, y: 4)
                    }
                    .buttonStyle(.plain)
                    .help(store.player.wantsPlayback ? "暂停 (空格)" : "播放 (空格)")

                    podIconButton("forward.fill", size: 15, help: "下一首 (⌘→)") {
                        store.player.next()
                    }

                    if !compactPod {
                        podIconButton(
                            store.player.repeatMode == .one ? "repeat.1" : "repeat",
                            size: 13,
                            active: store.player.repeatMode != .off,
                            help: "切换循环模式"
                        ) {
                            store.player.cycleRepeatMode()
                        }

                        Button {
                            volumeDraft = Double(store.player.userVolume)
                            volumePopoverOpen.toggle()
                        } label: {
                            Image(systemName: store.player.userVolume <= 0.01 ? "speaker.slash.fill" : "speaker.wave.2.fill")
                                .font(.system(size: 13))
                                .foregroundStyle(MacArtFloatTokens.ink.opacity(volumePopoverOpen ? 1.0 : 0.72))
                                .frame(width: 28, height: 28)
                                .shadow(color: .black.opacity(0.72), radius: 3, y: 1)
                        }
                        .buttonStyle(.plain)
                        .help("音量与输出设备")
                        .popover(isPresented: $volumePopoverOpen) {
                            stageVolumePopover
                        }
                    }
                }
                .fixedSize()

                // Right Flank: Queue Badge + Stage Chips + Unified Song Art Capsule
                HStack(spacing: compactPod ? 4 : 6) {
                    if activeQueueCount > 0 {
                        Button {
                            drawExpandQueueOnAppear = true
                            withAnimation(.easeOut(duration: 0.18)) {
                                if !drawerMode.isDraw {
                                    drawerMode = .draw(inheritedStyleKey: nil, inheritedStyleLabel: nil)
                                }
                            }
                        } label: {
                            HStack(spacing: 5) {
                                Circle()
                                    .fill(MacArtFloatTokens.warmAmber)
                                    .frame(width: 6, height: 6)
                                Text(compactPod ? "\(activeQueueCount)" : "队列 \(activeQueueCount)")
                                    .font(.system(size: 11.5, weight: .semibold).monospacedDigit())
                                    .foregroundStyle(MacArtFloatTokens.warmAmberInk)
                            }
                            .padding(.horizontal, compactPod ? 8 : 10)
                            .frame(height: 30)
                            .background(MacArtFloatTokens.warmAmber.opacity(0.18), in: Capsule())
                        }
                        .buttonStyle(.plain)
                        .help("正在生成 \(activeQueueCount) 张曲绘，点击展开队列")
                    }

                    podIconButton("list.bullet", size: 13.5, active: showingQueueDrawer, help: "播放队列\(desktop.shortcuts.hintSuffix(for: .musicQueue))") {
                        withAnimation(.easeOut(duration: 0.18)) { showingQueueDrawer.toggle() }
                    }

                    if !compactPod {
                        podIconButton("quote.bubble", size: 13.5, help: "切换到纯歌词页") {
                            desktop.stagePanel = "歌词"
                            desktop.showStagePanel = true
                        }
                    }

                    // Unified Song Art Capsule (Hakoniwa `.spm-art-capsule`: See ‹ 1/N › + Idea 🎲 + Draw ✏️)
                    HStack(spacing: 2) {
                        if stageShowingArt {
                            if shownArtCount >= 2 && story == nil {
                                capsuleMiniButton(icon: "chevron.left", help: "上一张曲绘\(desktop.shortcuts.hintSuffix(for: .musicArtPrev))") { step(-1) }
                            }

                            Button {
                                withAnimation(.easeOut(duration: 0.18)) {
                                    drawerMode = drawerMode.isSee ? .none : .see
                                }
                            } label: {
                                Text(story != nil ? "故事 · \(scene?.sceneNo ?? 1)/\(story?.sceneCount ?? 0)" : "\(currentPos)/\(max(1, shownArtCount))")
                                    .font(.system(size: 12, weight: .semibold).monospacedDigit())
                                    .foregroundStyle(drawerMode.isSee ? MacArtFloatTokens.warmAmberInk : MacArtFloatTokens.ink)
                                    .padding(.horizontal, 8)
                                    .frame(height: 28)
                                    .background(drawerMode.isSee ? MacArtFloatTokens.ink.opacity(0.16) : Color.clear, in: Capsule())
                            }
                            .buttonStyle(.plain)
                            .help("点开挑图、打分、标感觉与修补")

                            if shownArtCount >= 2 && story == nil {
                                capsuleMiniButton(icon: "chevron.right", help: "下一张曲绘\(desktop.shortcuts.hintSuffix(for: .musicArtNext))") { step(1) }
                            }
                        } else {
                            Button {
                                if !works.isEmpty {
                                    artHiddenByUser = false
                                } else {
                                    withAnimation(.easeOut(duration: 0.18)) {
                                        drawerMode = .draw(inheritedStyleKey: nil, inheritedStyleLabel: nil)
                                    }
                                }
                            } label: {
                                HStack(spacing: 4) {
                                    Image(systemName: "sparkles")
                                        .font(.system(size: 11.5, weight: .semibold))
                                    Text(shownArtCount > 0 ? "曲绘 · \(shownArtCount)" : "曲绘")
                                        .font(.system(size: 12, weight: .medium))
                                }
                                .foregroundStyle(MacArtFloatTokens.ink.opacity(0.92))
                                .padding(.horizontal, 9)
                                .frame(height: 28)
                            }
                            .buttonStyle(.plain)
                            .help(shownArtCount > 0 ? "铺开本曲曲绘" : "给这首歌画曲绘")
                        }

                        Divider().frame(height: 14).overlay(Color.white.opacity(0.16))

                        capsuleMiniButton(
                            icon: "dice",
                            active: drawerMode.isIdea,
                            help: "抽曲绘灵感（意外相遇 / 平行世界 / 歌词瞬间 / 盲盒）"
                        ) {
                            withAnimation(.easeOut(duration: 0.18)) {
                                drawerMode = drawerMode.isIdea ? .none : .idea(sourceImageID: effectiveDisplayedArt?.id)
                            }
                        }

                        Button {
                            withAnimation(.easeOut(duration: 0.18)) {
                                drawerMode = drawerMode.isDraw ? .none : .draw(inheritedStyleKey: nil, inheritedStyleLabel: nil)
                            }
                        } label: {
                            HStack(spacing: 4) {
                                Image(systemName: "pencil")
                                    .font(.system(size: 11.5, weight: .semibold))
                                Text("画")
                                    .font(.system(size: 12, weight: .semibold))
                            }
                            .foregroundStyle(drawerMode.isDraw ? MacArtFloatTokens.onSolid : MacArtFloatTokens.ink)
                            .padding(.horizontal, 10)
                            .frame(height: 28)
                            .background(drawerMode.isDraw ? MacArtFloatTokens.solidFill : Color.clear, in: Capsule())
                        }
                        .buttonStyle(.plain)
                        .help("打开无框画图面板")
                    }
                    .fixedSize()
                    .padding(.horizontal, 4)
                    .frame(height: 34)
                    .background(
                        stageShowingArt
                            ? Color(red: 1.0, green: 246 / 255, blue: 230 / 255).opacity(0.13)
                            : Color.white.opacity(0.09),
                        in: Capsule()
                    )
                    .overlay(
                        Capsule().strokeBorder(Color.white.opacity(0.14), lineWidth: 0.6)
                    )
                }
                .frame(maxWidth: .infinity, alignment: .trailing)
            }

            // Bottom Row: Full-width sleek seek bar
            MacPlaybackScrubber(store: store, compact: true, lightOnDark: true)
                .frame(height: 12)
        }
        .padding(.horizontal, compactPod ? 18 : 26)
        .padding(.bottom, 14)
        .padding(.top, 4)
    }

    private func podIconButton(
        _ icon: String,
        size: CGFloat,
        active: Bool = false,
        tint: Color? = nil,
        help: String,
        action: @escaping () -> Void
    ) -> some View {
        Button(action: action) {
            Image(systemName: icon)
                .font(.system(size: size, weight: active ? .semibold : .medium))
                .foregroundStyle(tint ?? (active ? MacArtFloatTokens.warmAmber : MacArtFloatTokens.ink.opacity(0.76)))
                .frame(width: 28, height: 28)
                .background(active ? Color.white.opacity(0.12) : Color.clear, in: Circle())
                .shadow(color: .black.opacity(0.72), radius: 3, y: 1)
                .contentShape(Circle())
        }
        .buttonStyle(.plain)
        .help(help)
    }

    private func capsuleMiniButton(icon: String, active: Bool = false, help: String, action: @escaping () -> Void) -> some View {
        Button(action: action) {
            Image(systemName: icon)
                .font(.system(size: 11.5, weight: .semibold))
                .foregroundStyle(active ? MacArtFloatTokens.warmAmber : MacArtFloatTokens.ink.opacity(0.86))
                .frame(width: 26, height: 28)
                .background(active ? MacArtFloatTokens.ink.opacity(0.14) : Color.clear, in: Circle())
                .contentShape(Circle())
        }
        .buttonStyle(.plain)
        .help(help)
    }

    private func stageMoreMenu(includeFoldedTransport: Bool) -> some View {
        Menu {
            if includeFoldedTransport {
                Button(store.player.shuffleEnabled ? "关闭随机播放" : "开启随机播放") {
                    store.player.toggleShuffle()
                }
                Button("切换循环模式") {
                    store.player.cycleRepeatMode()
                }
                Button("音量与输出设备…") {
                    volumeDraft = Double(store.player.userVolume)
                    volumePopoverOpen = true
                }
                Button("切换到纯歌词页") {
                    desktop.stagePanel = "歌词"
                    desktop.showStagePanel = true
                }
                Divider()
            }
            if let art = effectiveDisplayedArt, scene == nil, isFrameSynced {
                Button("调整取景裁切") {
                    cropTargetArtID = art.id
                    crop = store.artCropTransform(for: art.id)
                }
                Button("设为桌面壁纸") {
                    Task { await MacArtExportHelper.setAsDesktopWallpaper(store: store, imageID: art.id, title: song.title, path: art.url) }
                }
                Button("导出原图…") {
                    Task { await MacArtExportHelper.exportOriginalImage(store: store, imageID: art.id, title: song.title, path: art.url) }
                }
                Divider()
            }
            if !store.stories(forLandscape: true).isEmpty {
                Button("打开连续故事分镜板…") { showingStoryboard = true }
            }
            Button("选择歌词候选…") { showingLyricsPicker = true }
            Button("曲绘默认规则与美学 DNA") {
                withAnimation(.easeOut(duration: 0.18)) { drawerMode = .rules }
            }
            Divider()
            if let albumID = song.albumId, !albumID.isEmpty {
                Button("前往专辑") { onNavigate?(.album(id: albumID)) }
            }
            if let artistID = song.artistId, !artistID.isEmpty {
                Button("前往艺人") { onNavigate?(.artist(id: artistID)) }
            }
            Button("打开曲绘画册") { openGallery() }
            Button("返回曲库") { returnToLibrary() }
        } label: {
            Image(systemName: "ellipsis")
                .font(.system(size: 13.5, weight: .medium))
                .foregroundStyle(MacArtFloatTokens.ink.opacity(0.76))
                .frame(width: 28, height: 28)
                .shadow(color: .black.opacity(0.72), radius: 3, y: 1)
                .contentShape(Circle())
        }
        .menuStyle(.borderlessButton)
        .menuIndicator(.hidden)
        .fixedSize()
        .help("更多操作")
    }

    private var stageVolumePopover: some View {
        VStack(alignment: .leading, spacing: 10) {
            Text("音量").font(.caption).foregroundStyle(.secondary)
            Slider(value: $volumeDraft, in: 0...1)
                .onChange(of: volumeDraft) { _, val in
                    store.player.setUserVolume(Float(val))
                }
            if !desktop.audioOutput.devices.isEmpty {
                Divider()
                Text("输出设备（仅 Tone）").font(.caption).foregroundStyle(.secondary)
                Button {
                    desktop.audioOutput.selectSystemDefaultOutput()
                } label: {
                    HStack(spacing: 6) {
                        Text("跟随系统默认").font(.caption)
                        Spacer()
                        if desktop.audioOutput.isFollowingSystemDefault {
                            Image(systemName: "checkmark").font(.system(size: 10, weight: .bold))
                        }
                    }
                    .contentShape(Rectangle())
                }
                .buttonStyle(.plain)
                ForEach(desktop.audioOutput.devices) { device in
                    let pinned = !desktop.audioOutput.isFollowingSystemDefault && desktop.audioOutput.isSelected(device)
                    Button {
                        _ = desktop.audioOutput.selectOutputDevice(device.id)
                    } label: {
                        HStack(spacing: 6) {
                            Text(device.name).font(.caption).lineLimit(1)
                            Spacer()
                            if pinned {
                                Image(systemName: "checkmark").font(.system(size: 10, weight: .bold))
                            }
                        }
                        .contentShape(Rectangle())
                    }
                    .buttonStyle(.plain)
                }
            }
        }
        .padding(14)
        .frame(width: 220)
    }

    private func returnToLibrary() {
        if let onReturnToLibrary {
            onReturnToLibrary()
        } else {
            withAnimation(reduceMotion ? nil : .easeInOut(duration: 0.22)) {
                desktop.showsStage = false
            }
        }
    }

    private func openGallery() {
        if let onOpenGallery {
            onOpenGallery()
        } else {
            desktop.sidebarSelection = .gallery
            desktop.showsStage = false
        }
    }

    // MARK: - Direct On-Stage Framing Crop Layer

    private func stageCropInteractiveLayer(canvasSize: CGSize) -> some View {
        let naturalSize = frame?.size ?? CGSize(width: 1600, height: 1000)
        return ZStack {
            GeometryReader { g in
                Path { path in
                    for i in 1...2 {
                        let x = g.size.width * CGFloat(i) / 3
                        let y = g.size.height * CGFloat(i) / 3
                        path.move(to: CGPoint(x: x, y: 0))
                        path.addLine(to: CGPoint(x: x, y: g.size.height))
                        path.move(to: CGPoint(x: 0, y: y))
                        path.addLine(to: CGPoint(x: g.size.width, y: y))
                    }
                }
                .stroke(Color.white.opacity(0.20), lineWidth: 0.6)
            }
            .allowsHitTesting(false)

            MacCropWheelZoomOverlay { delta in
                guard let cur = crop else { return }
                let factor = max(0.85, min(1.18, 1.0 + delta))
                crop = cur.applying(magnification: factor).clamped(imageSize: naturalSize, canvasSize: canvasSize)
            }
        }
        .contentShape(Rectangle())
        .gesture(
            DragGesture(minimumDistance: 1)
                .onChanged { value in
                    if cropAnchor == nil { cropAnchor = crop }
                    guard let base = cropAnchor else { return }
                    crop = base.applying(panDelta: value.translation, imageSize: naturalSize, canvasSize: canvasSize)
                }
                .onEnded { _ in cropAnchor = nil }
        )
        .simultaneousGesture(
            MagnifyGesture()
                .onChanged { value in
                    if cropAnchor == nil { cropAnchor = crop }
                    guard let base = cropAnchor else { return }
                    crop = base.applying(magnification: value.magnification).clamped(imageSize: naturalSize, canvasSize: canvasSize)
                }
                .onEnded { _ in cropAnchor = nil }
        )
    }

    private func stageCropDock(activeCrop: ArtCropTransform) -> some View {
        HStack(spacing: 12) {
            Image(systemName: "crop")
                .font(.system(size: 13, weight: .semibold))
                .foregroundStyle(MacArtFloatTokens.warmAmber)
            Text("拖拽移动画面 · 滚轮/双指缩放（\(String(format: "%.2fx", activeCrop.scale))）")
                .font(.system(size: 12, weight: .medium).monospacedDigit())
                .foregroundStyle(MacArtFloatTokens.ink.opacity(0.88))

            MacArtFloatTextButton(title: "复位", fontSize: 12, disabled: activeCrop.isIdentity) {
                crop = .identity
            }
            MacArtFloatTextButton(title: "取消", muted: true, fontSize: 12) {
                crop = nil
                cropTargetArtID = nil
            }
            MacArtSolidCTA(title: "保存取景", compact: true) {
                if let targetID = cropTargetArtID ?? effectiveDisplayedArt?.id, let finalCrop = crop {
                    store.setArtCropTransform(finalCrop, for: targetID)
                    store.showToast("已保存桌面取景构图")
                }
                crop = nil
                cropTargetArtID = nil
            }
        }
        .padding(.horizontal, 18)
        .padding(.vertical, 9)
        .background(Color(red: 18 / 255, green: 17 / 255, blue: 16 / 255).opacity(0.76), in: Capsule())
        .overlay(Capsule().strokeBorder(Color.white.opacity(0.16), lineWidth: 0.7))
    }

    // MARK: - Artwork Loader & Profile Analyzer

    private func loadArtwork(size: CGSize) async {
        guard let path else {
            frame = nil
            displayedImageID = nil
            previousFrame = nil
            frameToken = ""
            failed = false
            visualProfile = .fallback
            return
        }
        let targetImageID = (scene == nil) ? effectiveDisplayedArt?.id : nil
        failed = false
        guard let url = MacArtExportHelper.resolvedURL(store: store, path: path) else {
            frame = nil
            displayedImageID = nil
            failed = true
            return
        }
        let scale = NSScreen.main?.backingScaleFactor ?? 2
        let target = CGSize(
            width: max(1200, min(2800, size.width * scale)),
            height: max(800, min(1800, size.height * scale))
        )
        let req = ImageRequest(url: url, processors: [.resize(size: target, contentMode: .aspectFill)])
        do {
            let loaded = try await store.library.imagePipeline.image(for: req)
            guard !Task.isCancelled else { return }
            let nextToken = "\(path)-\(retry)"
            let serverSide = (story == nil) ? effectiveDisplayedArt?.lyricSide : nil
            let cropSnap = activeCrop
            let profile = await Task.detached(priority: .userInitiated) {
                SongArtAnalyzer.computeSync(image: loaded, serverLyricSide: serverSide, crop: cropSnap, canvasSize: size)
            }.value
            guard !Task.isCancelled else { return }
            if let existing = frame, frameToken != nextToken {
                previousFrame = existing
            }
            visualProfile = profile
            frameToken = nextToken
            frame = loaded
            displayedImageID = targetImageID
            failed = false
            if let cur = current {
                carriedArt = cur
            }
        } catch {
            if !Task.isCancelled {
                frame = nil
                displayedImageID = nil
                failed = true
            }
        }
    }

    static func lyricFont(size: CGFloat, weight: Font.Weight, serif: Bool, japanese: Bool) -> Font {
        guard serif else {
            return .system(size: size, weight: weight)
        }
        let name = japanese ? "Hiragino Mincho ProN" : "Songti SC"
        if NSFont(name: name, size: size) != nil {
            return .custom(name, size: size)
        }
        return .system(size: size, weight: weight, design: .serif)
    }
}

// MARK: - Immersed 2px Bottom Progress Hairline

private struct MacArtImmersedHairlineBar: View {
    let store: YinqiStore
    @Environment(\.accessibilityReduceMotion) private var reduceMotion

    var body: some View {
        let tint = store.player.artworkPalette.accentTint
        TimelineView(.animation(minimumInterval: 1.0 / 12.0, paused: !store.player.isPlaying)) { tick in
            let duration = max(1, store.player.duration)
            let pos = store.player.interpolatedPosition(at: tick.date)
            let frac = min(1, max(0, pos / duration))
            GeometryReader { g in
                ZStack(alignment: .leading) {
                    Rectangle().fill(Color.white.opacity(0.08))
                    Rectangle()
                        .fill(
                            LinearGradient(
                                colors: [tint.opacity(0.75), MacArtFloatTokens.solidFill.opacity(0.92)],
                                startPoint: .leading,
                                endPoint: .trailing
                            )
                        )
                        .frame(width: g.size.width * frac)
                        .shadow(color: tint.opacity(0.55), radius: 5, y: -1)
                }
            }
            .frame(height: 2)
        }
    }
}

// MARK: - Editorial Colophon (唱片落款 · 静息态无框落款 + 24pt 呼吸丝线，自动避让歌词侧)

private struct MacArtEditorialColophon: View {
    let song: Song
    let formLabel: String?
    let styleLabel: String?
    let storyTitle: String?
    let profile: SongArtVisualProfile
    let quietOnLeft: Bool
    let useSerif: Bool
    let isJapanese: Bool
    let wantsPlayback: Bool

    private var alignLeading: Bool { !quietOnLeft }

    private var subtitleLine: String {
        var parts: [String] = []
        let cleanArtist = song.artist.trimmingCharacters(in: .whitespacesAndNewlines)
        let cleanAlbum = song.album.trimmingCharacters(in: .whitespacesAndNewlines)
        if !cleanArtist.isEmpty { parts.append(cleanArtist) }
        if !cleanAlbum.isEmpty && cleanAlbum != song.title { parts.append(cleanAlbum) }
        if let storyTitle, !storyTitle.isEmpty {
            parts.append(storyTitle)
        } else {
            if let formLabel, !formLabel.isEmpty {
                parts.append(formLabel)
            }
            if let styleLabel, !styleLabel.isEmpty {
                parts.append(styleLabel)
            }
        }
        return parts.joined(separator: " · ")
    }

    var body: some View {
        let cornerMetrics = profile.metrics(for: alignLeading ? .topLeading : .topTrailing)
        let brightCorner = cornerMetrics.luma >= 0.56
        return VStack(alignment: alignLeading ? .leading : .trailing, spacing: 4) {
            if !subtitleLine.isEmpty {
                Text(subtitleLine)
                    .font(.system(size: 11, weight: .semibold))
                    .tracking(0.5)
                    .foregroundStyle(MacArtFloatTokens.ink.opacity(brightCorner ? 0.88 : 0.68))
                    .lineLimit(1)
            }
            Text(song.title)
                .font(MacArtStage.lyricFont(size: 19, weight: .bold, serif: useSerif, japanese: isJapanese))
                .tracking(-0.3)
                .foregroundStyle(MacArtFloatTokens.ink.opacity(0.96))
                .lineLimit(1)
            Capsule()
                .fill(MacArtFloatTokens.warmAmber.opacity(wantsPlayback ? 0.85 : 0.45))
                .frame(width: 24, height: 1.5)
                .padding(.top, 2)
        }
        .padding(.horizontal, brightCorner ? 14 : 0)
        .padding(.vertical, brightCorner ? 9 : 0)
        .background(
            brightCorner
                ? AnyShapeStyle(Color(red: 16 / 255, green: 15 / 255, blue: 18 / 255).opacity(0.46))
                : AnyShapeStyle(Color.clear),
            in: RoundedRectangle(cornerRadius: 12, style: .continuous)
        )
        .shadow(color: .black.opacity(brightCorner ? 0.85 : 0.68), radius: 10, y: 2)
        .frame(maxWidth: .infinity, maxHeight: .infinity, alignment: alignLeading ? .topLeading : .topTrailing)
        .padding(.top, 28)
        .padding(.horizontal, 42)
        .allowsHitTesting(false)
    }
}

// MARK: - Editorial Multi-Line Lyric Block (画风匹配字体 · 侧栏 / 纵排诗笺 / 逐字扫光 / 注音)

private struct MacArtLyricBlock: View {
    let store: YinqiStore
    let song: Song
    let style: ArtLyricStyle
    let ink: LyricInkTheme
    let alignment: HorizontalAlignment
    let maxVerticalHeight: CGFloat
    let showSurroundingLines: Bool
    var compact: Bool = false
    var useSerif: Bool = false
    var isJapanese: Bool = false

    @Environment(\.accessibilityReduceMotion) private var reduceMotion
    @State private var activeIndex: Int?

    private var items: [LyricDisplayItem] {
        store.currentLyricsSongID == song.id ? store.currentLyricItems : []
    }

    private var textAlignment: TextAlignment {
        switch alignment {
        case .leading: .leading
        case .trailing: .trailing
        default: .center
        }
    }

    private func adjacentLine(from idx: Int, delta: Int) -> String? {
        var cursor = idx + delta
        while items.indices.contains(cursor) {
            if let text = items[cursor].lineText, !text.isEmpty, !items[cursor].isCredit {
                return text
            }
            cursor += delta
        }
        return nil
    }

    var body: some View {
        let resolvedIdx = activeIndex.flatMap { items.indices.contains($0) ? $0 : nil }
            ?? items.firstIndex(where: \.isPlayableLine)
        let item = resolvedIdx.map { items[$0] }
        let prevText = showSurroundingLines ? resolvedIdx.flatMap { adjacentLine(from: $0, delta: -1) } : nil
        let nextText = showSurroundingLines ? resolvedIdx.flatMap { adjacentLine(from: $0, delta: 1) } : nil

        Group {
            if style == .vertical {
                verticalBody(item: item, prevText: prevText)
            } else {
                horizontalBody(item: item, prevText: prevText, nextText: nextText)
            }
        }
        .animation(reduceMotion ? nil : .easeInOut(duration: 0.24), value: item?.id)
        .background {
            TimelineView(.animation(minimumInterval: 1.0 / 15.0, paused: !store.player.isPlaying)) { tick in
                let secs = store.player.interpolatedPosition(at: tick.date)
                let resolved = LyricModel.activeIndex(in: items, atSeconds: secs, offsetSeconds: store.lyricOffsetSeconds)
                Color.clear
                    .frame(width: 0, height: 0)
                    .onChange(of: resolved, initial: true) { _, next in
                        if activeIndex != next { activeIndex = next }
                    }
            }
            .allowsHitTesting(false)
        }
    }

    @ViewBuilder
    private func verticalBody(item: LyricDisplayItem?, prevText: String?) -> some View {
        if let item, case .line(let text, let translation, _, _, _) = item.kind {
            VStack(alignment: alignment, spacing: 14) {
                HStack(alignment: .top, spacing: 14) {
                    if let prevText {
                        MacArtVerticalText(
                            text: prevText,
                            color: ink.primaryColor.opacity(0.36),
                            fontSize: 16,
                            maxHeight: maxVerticalHeight,
                            shadowColor: ink.shadowColor
                        )
                    }
                    MacArtVerticalText(
                        text: text,
                        color: ink.primaryColor.opacity(0.96),
                        fontSize: 23,
                        maxHeight: maxVerticalHeight,
                        shadowColor: ink.shadowColor
                    )
                }

                if store.showLyricTranslation, let translation, !translation.isEmpty {
                    Text(verbatim: translation)
                        .font(MacArtStage.lyricFont(size: 13.5, weight: .medium, serif: useSerif, japanese: false))
                        .foregroundStyle(ink.translationColor)
                        .multilineTextAlignment(textAlignment)
                        .lineLimit(2)
                        .frame(maxWidth: 260, alignment: alignment == .trailing ? .trailing : .leading)
                        .shadow(color: ink.shadowColor, radius: 5, y: 1.5)
                }
            }
        } else if let item, case .interlude(let untilMS) = item.kind {
            interludeView(item: item, untilMS: untilMS)
        }
    }

    @ViewBuilder
    private func horizontalBody(item: LyricDisplayItem?, prevText: String?, nextText: String?) -> some View {
        let activeSize: CGFloat = compact ? 18.5 : 27
        let subSize: CGFloat = compact ? 12.5 : 15
        let surroundSize: CGFloat = compact ? 13 : 15.5
        let mainFont = MacArtStage.lyricFont(size: activeSize, weight: .semibold, serif: useSerif, japanese: isJapanese)

        VStack(alignment: alignment, spacing: compact ? 5 : 12) {
            if let prevText {
                Text(verbatim: prevText)
                    .font(MacArtStage.lyricFont(size: surroundSize, weight: .medium, serif: useSerif, japanese: isJapanese))
                    .foregroundStyle(ink.primaryColor.opacity(0.36))
                    .multilineTextAlignment(textAlignment)
                    .lineLimit(2)
                    .shadow(color: ink.shadowColor, radius: 5, y: 1)
            }

            if let item {
                switch item.kind {
                case .line(let text, let sub, _, _, let words):
                    TimelineView(.animation(minimumInterval: 1.0 / 30.0, paused: !store.player.isPlaying || reduceMotion)) { tick in
                        let secs = store.player.interpolatedPosition(at: tick.date)
                        let nowMS = (secs + store.lyricOffsetSeconds) * 1000
                        Group {
                            if item.hasRuby {
                                RubyLyricFlowView(
                                    segments: item.rubySegments,
                                    font: mainFont,
                                    fontSize: activeSize,
                                    tracking: -0.35,
                                    alignment: alignment,
                                    color: ink.primaryColor,
                                    rubyColor: ink.primaryColor.opacity(0.74),
                                    words: words,
                                    lineStartMS: item.startMS,
                                    nowMS: nowMS,
                                    isActive: true,
                                    reduceMotion: reduceMotion
                                )
                            } else if !words.isEmpty && item.startMS != nil && store.player.isPlaying {
                                HakoniwaActiveLyricText(
                                    text: text,
                                    words: words,
                                    lineStartMS: item.startMS,
                                    lineEndMS: item.endMS,
                                    nowMS: nowMS,
                                    font: mainFont,
                                    fontSize: activeSize,
                                    tracking: -0.35,
                                    lineSpacing: 4,
                                    alignment: textAlignment,
                                    ink: ink,
                                    reduceMotion: reduceMotion,
                                    showsOpticalShadows: false,
                                    lineLimit: compact ? 1 : 3
                                )
                            } else {
                                Text(verbatim: text)
                                    .font(mainFont)
                                    .tracking(-0.3)
                                    .foregroundStyle(ink.primaryColor)
                                    .multilineTextAlignment(textAlignment)
                                    .lineLimit(compact ? 1 : 3)
                            }
                        }
                    }
                    .shadow(color: ink.shadowColor, radius: 8, y: 2)

                    if store.showLyricTranslation, let sub, !sub.isEmpty {
                        Text(verbatim: sub)
                            .font(MacArtStage.lyricFont(size: subSize, weight: .medium, serif: useSerif, japanese: false))
                            .foregroundStyle(ink.translationColor)
                            .multilineTextAlignment(textAlignment)
                            .lineLimit(compact ? 1 : 2)
                            .shadow(color: ink.shadowColor, radius: 5, y: 1.5)
                    }

                case .interlude(let untilMS):
                    interludeView(item: item, untilMS: untilMS)
                }
            }

            if let nextText {
                Text(verbatim: nextText)
                    .font(MacArtStage.lyricFont(size: surroundSize, weight: .medium, serif: useSerif, japanese: isJapanese))
                    .foregroundStyle(ink.primaryColor.opacity(0.40))
                    .multilineTextAlignment(textAlignment)
                    .lineLimit(2)
                    .shadow(color: ink.shadowColor, radius: 5, y: 1)
            }
        }
    }

    private var frameAlignment: Alignment {
        switch alignment {
        case .leading: .leading
        case .trailing: .trailing
        default: .center
        }
    }

    private func interludeView(item: LyricDisplayItem, untilMS: Double) -> some View {
        TimelineView(.animation(minimumInterval: 1.0 / 30.0, paused: !store.player.isPlaying || reduceMotion)) { tick in
            let secs = store.player.interpolatedPosition(at: tick.date)
            let pulse = (store.currentAudioIntel?.songID == song.id)
                ? (store.currentAudioIntel?.beatPulse(at: secs) ?? 0)
                : 0
            HakoniwaInterludeDots(
                startMS: item.startMS ?? 0,
                untilMS: untilMS,
                nowMS: (secs + store.lyricOffsetSeconds) * 1000,
                ink: ink,
                dotSize: 9,
                alignment: frameAlignment,
                showsShadow: false,
                reduceMotion: reduceMotion,
                beatPulse: pulse
            )
        }
        .frame(height: 28)
    }
}

// MARK: - Interactive Story Timeline Track (macOS 连续故事分幕轨)

private struct MacArtStoryTrackBar: View {
    let story: SongArtStory
    let activeScene: SongArtStoryScene?
    let controlsVisible: Bool
    let store: YinqiStore
    let onJumpToScene: (SongArtStoryScene) -> Void
    let onOpenStoryboard: () -> Void
    let onInteraction: () -> Void
    let onInputActiveChanged: (Bool) -> Void

    private enum InlineAction: Equatable {
        case branch(Int)
        case redraw(Int)

        var sceneNo: Int {
            switch self { case .branch(let n), .redraw(let n): n }
        }
        var label: String {
            switch self { case .branch(let n): "第 \(n) 幕分叉"; case .redraw(let n): "重画第 \(n) 幕" }
        }
        var placeholder: String {
            switch self { case .branch: "换个走向（可留空）"; case .redraw: "怎么重画这一幕（可留空）" }
        }
    }

    @State private var hoveredSceneNo: Int?
    @State private var inlineAction: InlineAction?
    @State private var inputText = ""
    @State private var isSubmitting = false
    @State private var isRetryingStory = false
    @FocusState private var inputFocused: Bool

    private var isEmptyFailedStory: Bool {
        story.status == .failed && story.scenes.isEmpty
    }

    private var orderedScenes: [SongArtStoryScene] {
        let sorted = story.sortedScenes
        if !sorted.isEmpty { return sorted }
        let placeholderStatus: SongArtSceneStatus = story.status == .failed ? .failed : .pending
        return (1...max(1, story.sceneCount)).map { SongArtStoryScene(id: -$0, sceneNo: $0, status: placeholderStatus) }
    }

    private var hoveredScene: SongArtStoryScene? {
        guard let hoveredSceneNo else { return nil }
        return orderedScenes.first { $0.sceneNo == hoveredSceneNo }
    }

    var body: some View {
        VStack(alignment: .leading, spacing: 8) {
            if controlsVisible, let action = inlineAction {
                HStack(spacing: 8) {
                    Text(action.label)
                        .font(.system(size: 11.5, weight: .semibold))
                        .foregroundStyle(MacArtFloatTokens.warmAmber)

                    TextField(action.placeholder, text: $inputText)
                        .textFieldStyle(.plain)
                        .font(.system(size: 12))
                        .foregroundStyle(.white)
                        .focused($inputFocused)
                        .frame(minWidth: 200, maxWidth: 320)
                        .onSubmit { submitInline(action) }

                    MacArtSolidCTA(title: isSubmitting ? "提交中…" : "提交", compact: true, disabled: isSubmitting) {
                        submitInline(action)
                    }

                    Button { closeInline() } label: {
                        Image(systemName: "xmark")
                            .font(.system(size: 10.5, weight: .semibold))
                            .foregroundStyle(.white.opacity(0.75))
                            .frame(width: 22, height: 22)
                    }
                    .buttonStyle(.plain)
                }
                .padding(.horizontal, 14)
                .frame(height: 36)
                .background(Color(red: 18 / 255, green: 17 / 255, blue: 16 / 255).opacity(0.76), in: Capsule())
                .overlay(Capsule().strokeBorder(Color.white.opacity(0.16), lineWidth: 0.7))
                .transition(.opacity)
            } else if controlsVisible, isEmptyFailedStory {
                HStack(spacing: 6) {
                    Text("故事未生成")
                        .font(.system(size: 11, weight: .semibold))
                        .foregroundStyle(MacArtFloatTokens.softRose)
                    if !story.error.isEmpty {
                        Text(story.error)
                            .font(.system(size: 11.5))
                            .foregroundStyle(.white.opacity(0.84))
                            .lineLimit(1)
                    }
                }
                .padding(.horizontal, 11)
                .padding(.vertical, 4.5)
                .background(.black.opacity(0.46), in: Capsule())
            } else if controlsVisible, let preview = hoveredScene ?? activeScene {
                HStack(spacing: 6) {
                    Text(String(format: "第 %02d 幕", preview.sceneNo))
                        .font(.system(size: 11, weight: .semibold).monospacedDigit())
                        .foregroundStyle(MacArtFloatTokens.warmAmber)
                    if !preview.summary.isEmpty {
                        Text(preview.summary)
                            .font(.system(size: 11.5))
                            .foregroundStyle(.white.opacity(0.86))
                            .lineLimit(1)
                    } else if preview.isFailed {
                        Text("生成失败 · 点击重画")
                            .font(.system(size: 11.5))
                            .foregroundStyle(MacArtFloatTokens.softRose)
                    } else if !preview.isReady {
                        Text("绘制中…")
                            .font(.system(size: 11.5))
                            .foregroundStyle(.white.opacity(0.64))
                    }
                }
                .padding(.horizontal, 11)
                .padding(.vertical, 4.5)
                .background(.black.opacity(0.46), in: Capsule())
            }

            if controlsVisible {
                HStack(spacing: 10) {
                    HStack(spacing: 4) {
                        ForEach(orderedScenes) { sc in
                            segmentBar(for: sc, hairline: false)
                        }
                    }
                    .frame(minWidth: 240, maxWidth: 420)

                    HStack(spacing: 6) {
                        if isEmptyFailedStory {
                            MacArtFloatTextButton(title: isRetryingStory ? "重试中…" : "重试生成", selected: true, fontSize: 11.5) {
                                guard !isRetryingStory else { return }
                                isRetryingStory = true
                                onInteraction()
                                Task {
                                    defer { isRetryingStory = false }
                                    _ = await store.retryFailedStory(story)
                                }
                            }
                            .disabled(isRetryingStory)
                        }

                        MacArtFloatTextButton(title: "分镜板", systemImage: "rectangle.grid.2x2", fontSize: 11.5) {
                            onOpenStoryboard()
                        }

                        if !isEmptyFailedStory, let sc = activeScene {
                            if story.canBranch(fromScene: sc.sceneNo) {
                                MacArtFloatTextButton(title: "分叉", selected: inlineAction == .branch(sc.sceneNo), fontSize: 11.5) {
                                    toggleInline(.branch(sc.sceneNo))
                                }
                            }
                            if story.canRedraw(sceneNo: sc.sceneNo) {
                                MacArtFloatTextButton(title: "重画", selected: inlineAction == .redraw(sc.sceneNo), fontSize: 11.5) {
                                    toggleInline(.redraw(sc.sceneNo))
                                }
                            }
                        }

                        MacArtFloatTextButton(title: "退出故事", muted: true, fontSize: 11.5) {
                            store.selectActiveStory(nil, forSong: story.songId)
                        }
                    }
                }
                .padding(.horizontal, 14)
                .frame(height: 34)
                .background(Color(red: 18 / 255, green: 17 / 255, blue: 16 / 255).opacity(0.62), in: Capsule())
                .overlay(Capsule().strokeBorder(Color.white.opacity(0.14), lineWidth: 0.7))
            } else {
                HStack(spacing: 4) {
                    ForEach(orderedScenes) { sc in
                        segmentBar(for: sc, hairline: true)
                    }
                }
                .frame(maxWidth: 320)
                .opacity(0.24)
            }
        }
        .onChange(of: inlineAction) { _, next in
            onInputActiveChanged(next != nil)
        }
        .onChange(of: story.id) { _, _ in
            closeInline()
        }
    }

    private func segmentBar(for sc: SongArtStoryScene, hairline: Bool) -> some View {
        let isActive = sc.sceneNo == activeScene?.sceneNo
        let isHovered = sc.sceneNo == hoveredSceneNo
        let fill: Color = {
            if sc.isFailed { return MacArtFloatTokens.softRose }
            if isActive { return MacArtFloatTokens.warmAmber }
            if sc.isReady { return .white.opacity(isHovered ? 0.88 : 0.44) }
            return .white.opacity(0.18)
        }()

        return Button {
            onInteraction()
            if sc.isReady {
                onJumpToScene(sc)
            } else if sc.isFailed && story.canRedraw(sceneNo: sc.sceneNo) {
                toggleInline(.redraw(sc.sceneNo))
            }
        } label: {
            Capsule()
                .fill(fill)
                .frame(height: hairline ? 2 : (isActive || isHovered ? 5 : 3.5))
                .frame(maxWidth: .infinity)
                .padding(.vertical, hairline ? 2 : 9)
                .contentShape(Rectangle())
        }
        .buttonStyle(.plain)
        .onHover { inside in
            if !hairline {
                hoveredSceneNo = inside ? sc.sceneNo : (hoveredSceneNo == sc.sceneNo ? nil : hoveredSceneNo)
                if inside { onInteraction() }
            }
        }
    }

    private func toggleInline(_ next: InlineAction) {
        onInteraction()
        if inlineAction == next {
            closeInline()
        } else {
            inlineAction = next
            inputText = ""
            inputFocused = true
        }
    }

    private func closeInline() {
        inputFocused = false
        inlineAction = nil
        inputText = ""
    }

    private func submitInline(_ action: InlineAction) {
        guard !isSubmitting else { return }
        isSubmitting = true
        let clean = inputText.trimmingCharacters(in: .whitespacesAndNewlines)
        Task {
            let result: SongArtStory?
            switch action {
            case .branch(let no):
                result = await store.branchStory(story, fromScene: no, note: clean)
            case .redraw(let no):
                result = await store.redrawStoryScene(story, sceneNo: no, note: clean)
            }
            isSubmitting = false
            if result != nil {
                closeInline()
            }
        }
    }
}
