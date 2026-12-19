import CoreText
import Nuke
import NukeUI
import SwiftUI

enum ArtAutoFadePolicy {
    static let idleDurationSeconds: TimeInterval = 4.0

    static func shouldAutoFade(
        isArtMode: Bool,
        isPlaying: Bool,
        hasFailure: Bool,
        hasOrientationArt: Bool,
        hasModalOpen: Bool,
        isAdjustingFrame: Bool = false,
        isScrubbing: Bool = false
    ) -> Bool {
        isArtMode
            && isPlaying
            && !hasFailure
            && hasOrientationArt
            && !hasModalOpen
            && !isAdjustingFrame
            && !isScrubbing
    }
}

enum PlayerDismissAxis: Equatable, Sendable {
    case undecided
    case verticalDismiss
    case verticalDrawerOpen
    case verticalDrawerClose
    case ignored
}

enum PlayerDrawerDragOutcome: Equatable, Sendable {
    case none
    case openDrawer
    case closeDrawer
}

/// Unified `.global`-coordinate bidirectional vertical gesture state machine shared across Cover, Song Art, and Lyrics.
/// Supports an 18pt reversible hysteresis window before locking single axis, bottom-edge pull-up for the floating
/// creator drawer, and strict anti-bleed blocking so pulling down while the drawer is open never dismisses the player.
struct PlayerDismissDragState: Equatable, Sendable {
    static let hysteresisThreshold: CGFloat = 18
    static let drawerPullUpEdgeHeight: CGFloat = 64
    static let drawerPullUpMinTravel: CGFloat = 14

    var axis: PlayerDismissAxis = .undecided
    var offsetY: CGFloat = 0
    var drawerOffsetY: CGFloat = 0
    var isFinishingDismiss = false

    mutating func update(translation: CGSize) -> CGFloat {
        update(
            translation: translation,
            startLocationY: nil,
            containerHeight: 852,
            allowDrawerPullUp: false,
            isDrawerOpen: false
        )
    }

    mutating func update(
        translation: CGSize,
        startLocationY: CGFloat?,
        containerHeight: CGFloat,
        allowDrawerPullUp: Bool,
        isDrawerOpen: Bool = false
    ) -> CGFloat {
        guard !isFinishingDismiss else { return offsetY }
        let dx = abs(translation.width)
        let dy = translation.height

        if axis == .undecided {
            // Fast bottom-edge pull-up into the floating creator overlay (within 64pt of bottom edge).
            let inBottomPullUpZone: Bool = {
                guard allowDrawerPullUp, !isDrawerOpen else { return false }
                guard let startY = startLocationY else { return true }
                return startY >= max(0, containerHeight - Self.drawerPullUpEdgeHeight)
            }()
            if inBottomPullUpZone && dy <= -Self.drawerPullUpMinTravel && (-dy) >= dx * 1.5 {
                axis = .verticalDrawerOpen
            } else {
                // Reversible 18pt hysteresis window: stay undecided until intent is clear.
                guard max(dx, abs(dy)) >= Self.hysteresisThreshold else { return 0 }
                if dy > 0 && dy >= dx * 1.5 {
                    axis = isDrawerOpen ? .verticalDrawerClose : .verticalDismiss
                } else if inBottomPullUpZone && dy < 0 && (-dy) >= dx * 1.5 {
                    axis = .verticalDrawerOpen
                } else {
                    axis = .ignored
                    return 0
                }
            }
        }

        switch axis {
        case .verticalDismiss:
            offsetY = max(0, dy)
            drawerOffsetY = 0
            return offsetY
        case .verticalDrawerOpen:
            offsetY = 0
            drawerOffsetY = min(0, dy)
            return 0
        case .verticalDrawerClose:
            offsetY = 0
            drawerOffsetY = max(0, dy)
            return 0
        case .undecided, .ignored:
            return 0
        }
    }

    /// Returns `true` when the player should complete dismissal off-screen, or `false` to spring cleanly back to 0.
    mutating func finish(predictedEndHeight: CGFloat, containerHeight: CGFloat) -> Bool {
        let wasVertical = axis == .verticalDismiss
        axis = .undecided
        drawerOffsetY = 0
        guard wasVertical, !isFinishingDismiss else {
            if !isFinishingDismiss { offsetY = 0 }
            return false
        }
        let threshold = min(130, max(96, containerHeight * 0.16))
        let shouldDismiss = offsetY >= threshold || (offsetY >= 32 && predictedEndHeight >= 220)
        if shouldDismiss {
            isFinishingDismiss = true
            return true
        }
        offsetY = 0
        return false
    }

    /// Resolves whether a bottom pull-up or drawer pull-down gesture should open or close the creator drawer.
    /// Never dismisses the player.
    mutating func finishDrawerAction(predictedEndHeight: CGFloat) -> PlayerDrawerDragOutcome {
        let currentAxis = axis
        let travel = drawerOffsetY
        axis = .undecided
        drawerOffsetY = 0
        offsetY = 0
        switch currentAxis {
        case .verticalDrawerOpen:
            if travel <= -36 || predictedEndHeight <= -90 {
                return .openDrawer
            }
            return .none
        case .verticalDrawerClose:
            if travel >= 44 || predictedEndHeight >= 110 {
                return .closeDrawer
            }
            return .none
        default:
            return .none
        }
    }

    mutating func reset() {
        axis = .undecided
        offsetY = 0
        drawerOffsetY = 0
        isFinishingDismiss = false
    }
}

enum ArtVerticalPoem {
    private static let cjk = try! NSRegularExpression(pattern: #"[\p{Han}\p{Hiragana}\p{Katakana}\p{Hangul}]"#)
    static let ageOpacities = [1.0, 0.58, 0.34]

    static func supports(_ items: [LyricDisplayItem]) -> Bool {
        let lines = items.filter(\.isPlayableLine).compactMap(\.lineText)
        let count = lines.count { line in
            cjk.firstMatch(in: line, range: NSRange(line.startIndex..., in: line)) != nil
        }
        return !lines.isEmpty && count * 2 >= lines.count
    }

    // Current first, oldest last. Credits take no place in the poem; an interlude ends it.
    static func columns(
        in items: [LyricDisplayItem],
        advancing previous: [LyricDisplayItem],
        to active: Int?
    ) -> [LyricDisplayItem] {
        guard let active, items.indices.contains(active), items[active].isPlayableLine else { return [] }
        let current = items[active]
        guard let last = previous.first.flatMap({ items.firstIndex(of: $0) }) else { return [current] }
        if last == active { return previous }
        guard last < active, items[(last + 1)..<active].allSatisfy(\.isCredit) else { return [current] }
        return [current] + previous.prefix(2)
    }
}

/// Full-bleed interactive Song Art canvas supporting both single-image paging (`TabView(.page)`)
/// and multi-scene narrative story playback with crisp optical crossfades (`<= 0.30s`, zero Ken Burns drift,
/// zero black flash via `nextReadySceneURL` predecoding), direct pinch-to-frame, and 0.35s long-press pure view.
struct SongArtPagerStage: View {
    let arts: [SongArtImage]
    @Binding var selectedArtID: Int?
    let pipeline: ImagePipeline
    let http: MusicHTTP
    let palette: ArtworkPalette
    let coverArtwork: UIImage?
    let canvasSize: CGSize
    var isPlaying: Bool = false
    var isAdjustingFrame: Bool = false
    var isPagingLocked: Bool = false
    var activeStory: SongArtStory? = nil
    var activeStoryScene: SongArtStoryScene? = nil
    var nextReadySceneURL: String? = nil
    var framingSafeZone: CGRect? = nil
    @Binding var draftCropTransform: ArtCropTransform
    var cropTransformForArt: (Int) -> ArtCropTransform = { _ in .identity }
    var onActiveImageLoaded: (SongArtImage, UIImage) -> Void = { _, _ in }
    var onActiveSceneImageLoaded: (SongArtStoryScene, UIImage) -> Void = { _, _ in }
    var onSwipeStoryScene: (Int) -> Void = { _ in }
    var onDirectPinchChanged: (CGFloat) -> Void = { _ in }
    var onDirectPinchEnded: () -> Void = {}
    var onFramingGestureEnded: () -> Void = {}
    var onLongPressPureViewChanged: (Bool) -> Void = { _ in }
    var onLongPressSwipeUpMenu: () -> Void = {}
    var onTapCanvas: () -> Void

    @Environment(\.accessibilityReduceMotion) private var reduceMotion
    @State private var previousStoryScene: SongArtStoryScene? = nil
    @State private var currentStorySceneID: Int? = nil
    @State private var isPureViewHoldActive = false
    @State private var didTriggerHoldSwipeUp = false
    @GestureState private var isHoldGestureLive = false
    @State private var isDirectPinchActive = false

    private var activeIDBinding: Binding<Int> {
        Binding(
            get: {
                if let id = selectedArtID, arts.contains(where: { $0.imageId == id }) {
                    return id
                }
                return arts.first?.imageId ?? 0
            },
            set: { newID in
                if selectedArtID != newID {
                    selectedArtID = newID
                }
            }
        )
    }

    private var activeArt: SongArtImage? {
        if let id = selectedArtID, let hit = arts.first(where: { $0.imageId == id }) {
            return hit
        }
        return arts.first
    }

    private func resolvedURL(for raw: String?) -> URL? {
        guard let raw, !raw.isEmpty else { return nil }
        if raw.hasPrefix("file://") { return URL(string: raw) }
        return http.absoluteURL(path: raw)
    }

    var body: some View {
        let showingStoryFrame = activeStory != nil && activeStoryScene != nil
        ZStack {
            Color(red: 17 / 255, green: 17 / 255, blue: 16 / 255)
                .ignoresSafeArea()

            if let story = activeStory, let scene = activeStoryScene {
                storyStage(story: story, scene: scene)
                    .contentShape(Rectangle())
                    .onTapGesture {
                        if !isAdjustingFrame && !isPureViewHoldActive { onTapCanvas() }
                    }
                    .simultaneousGesture(storyHorizontalSwipeGesture, isEnabled: !isAdjustingFrame && !isPagingLocked)
                    .transition(.opacity)
            } else if arts.isEmpty {
                DefaultSongArtCanvas(palette: palette, coverArtwork: coverArtwork)
                    .frame(width: canvasSize.width, height: canvasSize.height)
                    .clipped()
                    .contentShape(Rectangle())
                    .onTapGesture(perform: onTapCanvas)
                    .transition(.opacity)
            } else {
                TabView(selection: activeIDBinding) {
                    ForEach(arts) { art in
                        let transform = (isAdjustingFrame && art.imageId == activeArt?.imageId)
                            ? draftCropTransform
                            : cropTransformForArt(art.imageId)
                        artPage(for: art, transform: transform)
                            .contentShape(Rectangle())
                            .onTapGesture {
                                if !isAdjustingFrame && !isPureViewHoldActive { onTapCanvas() }
                            }
                            .tag(art.imageId)
                    }
                }
                .tabViewStyle(.page(indexDisplayMode: .never))
                .scrollDisabled(isAdjustingFrame || isPagingLocked || isPureViewHoldActive)
                .frame(width: canvasSize.width, height: canvasSize.height)
                .clipped()
                .ignoresSafeArea()
                .transition(.opacity)
            }

            if isAdjustingFrame, let art = activeArt, !showingStoryFrame {
                SongArtFrameEditorSurface(
                    art: art,
                    canvasSize: canvasSize,
                    draftTransform: $draftCropTransform,
                    lyricSafeZone: framingSafeZone,
                    onGestureEnded: onFramingGestureEnded
                )
                .frame(width: canvasSize.width, height: canvasSize.height)
                .ignoresSafeArea()
            }
        }
        .frame(width: canvasSize.width, height: canvasSize.height)
        .clipped()
        .ignoresSafeArea()
        .simultaneousGesture(
            longPressPureViewGesture,
            isEnabled: !isAdjustingFrame && (showingStoryFrame || activeArt != nil)
        )
        .onChange(of: isHoldGestureLive) { _, live in
            if !live && isPureViewHoldActive {
                isPureViewHoldActive = false
                didTriggerHoldSwipeUp = false
                onLongPressPureViewChanged(false)
            }
        }
        .onChange(of: activeStoryScene?.id) { oldID, newID in
            guard oldID != newID else { return }
            if let oldID, let story = activeStory,
               let oldScene = story.scenes.first(where: { $0.id == oldID }), oldScene.isReady {
                previousStoryScene = oldScene
            }
            currentStorySceneID = newID
        }
        .task(id: nextReadySceneURL) {
            guard let nextURL = resolvedURL(for: nextReadySceneURL) else { return }
            _ = try? await pipeline.image(for: nextURL)
        }
        .animation(reduceMotion ? nil : .easeOut(duration: 0.18), value: arts.isEmpty)
        .animation(reduceMotion ? nil : .easeOut(duration: 0.22), value: showingStoryFrame)
    }

    // MARK: - Story Frame Stage (Crisp Optical Crossfade <= 0.30s, Zero Ken Burns)

    @ViewBuilder
    private func storyStage(story: SongArtStory, scene: SongArtStoryScene) -> some View {
        let fadeDuration: TimeInterval = reduceMotion ? 0.14 : min(0.30, scene.transition.duration)
        ZStack {
            DefaultSongArtCanvas(palette: palette, coverArtwork: coverArtwork)
                .frame(width: canvasSize.width, height: canvasSize.height)

            if let prev = previousStoryScene, prev.id != scene.id {
                storySceneLayer(scene: prev, notifyLoaded: false)
                    .allowsHitTesting(false)
            }

            storySceneLayer(scene: scene, notifyLoaded: true)
                .id(scene.id)
                .transition(.opacity)
        }
        .frame(width: canvasSize.width, height: canvasSize.height)
        .clipped()
        .ignoresSafeArea()
        .animation(.easeOut(duration: fadeDuration), value: scene.id)
    }

    @ViewBuilder
    private func storySceneLayer(scene: SongArtStoryScene, notifyLoaded: Bool) -> some View {
        let thumbURL = resolvedURL(for: scene.thumbUrl)
        let fullURL = resolvedURL(for: scene.url)
        ZStack {
            if let thumbURL {
                LazyImage(url: thumbURL) { state in
                    if let img = state.image {
                        img
                            .resizable()
                            .scaledToFill()
                            .frame(width: canvasSize.width, height: canvasSize.height)
                            .clipped()
                            .task(id: "story-thumb-\(scene.id)-\(notifyLoaded)-\(state.imageContainer != nil)") {
                                if notifyLoaded, let uiImg = state.imageContainer?.image {
                                    onActiveSceneImageLoaded(scene, uiImg)
                                }
                            }
                    }
                }
                .pipeline(pipeline)
            }

            if let fullURL {
                let maxPx = CGSize(
                    width: max(960, min(2048, ceil(canvasSize.width * 3 / 64) * 64)),
                    height: max(960, min(2400, ceil(canvasSize.height * 3 / 64) * 64))
                )
                let fullReq = ImageRequest(
                    url: fullURL,
                    processors: [.resize(size: maxPx, unit: .pixels, contentMode: .aspectFit, upscale: false)]
                )
                LazyImage(request: fullReq) { state in
                    if let img = state.image {
                        img
                            .resizable()
                            .scaledToFill()
                            .frame(width: canvasSize.width, height: canvasSize.height)
                            .clipped()
                            .transition(.opacity)
                            .task(id: "story-full-\(scene.id)-\(notifyLoaded)-\(state.imageContainer != nil)") {
                                if notifyLoaded, let uiImg = state.imageContainer?.image {
                                    onActiveSceneImageLoaded(scene, uiImg)
                                }
                            }
                    }
                }
                .pipeline(pipeline)
            }
        }
        .frame(width: canvasSize.width, height: canvasSize.height)
        .clipped()
    }

    // MARK: - Single / Multi-Image Art Page (Zero 24s Slow Drift, Crisp Direct Display)

    @ViewBuilder
    private func artPage(for art: SongArtImage, transform: ArtCropTransform) -> some View {
        let fullURL = resolvedURL(for: art.url)
        let thumbURL = resolvedURL(for: art.thumbUrl)
        let fallbackImgSize = CGSize(
            width: CGFloat(max(1, art.width ?? Int(canvasSize.width))),
            height: CGFloat(max(1, art.height ?? Int(canvasSize.height)))
        )

        let isActive = art.imageId == activeArt?.imageId

        ZStack {
            // Keep artwork-derived palette underneath while full-res decodes so paging never flashes black.
            DefaultSongArtCanvas(palette: palette, coverArtwork: coverArtwork)
                .frame(width: canvasSize.width, height: canvasSize.height)

            if let thumbURL {
                LazyImage(url: thumbURL) { state in
                    if let img = state.image {
                        let natural = state.imageContainer?.image.size ?? fallbackImgSize
                        let layout = transform.layout(imageSize: natural, canvasSize: canvasSize)
                        img
                            .resizable()
                            .frame(width: layout.renderedSize.width, height: layout.renderedSize.height)
                            .offset(layout.offset)
                            .task(id: "\(art.imageId)-\(art.lyricSide ?? "")-\(isActive)-\(state.imageContainer != nil)-\(Int(round(transform.scale * 100)))-\(Int(round(transform.offsetX * 100)))-\(Int(round(transform.offsetY * 100)))-\(Int(canvasSize.width))x\(Int(canvasSize.height))") {
                                if isActive, !isAdjustingFrame, let uiImg = state.imageContainer?.image {
                                    onActiveImageLoaded(art, uiImg)
                                }
                            }
                    }
                }
                .pipeline(pipeline)
            }

            if let fullURL {
                let maxPx = CGSize(
                    width: max(960, min(2048, ceil(canvasSize.width * 3 / 64) * 64)),
                    height: max(960, min(2400, ceil(canvasSize.height * 3 / 64) * 64))
                )
                let fullReq = ImageRequest(
                    url: fullURL,
                    processors: [.resize(size: maxPx, unit: .pixels, contentMode: .aspectFit, upscale: false)]
                )
                LazyImage(request: fullReq) { state in
                    if let img = state.image {
                        let natural = state.imageContainer?.image.size ?? fallbackImgSize
                        let layout = transform.layout(imageSize: natural, canvasSize: canvasSize)
                        img
                            .resizable()
                            .frame(width: layout.renderedSize.width, height: layout.renderedSize.height)
                            .offset(layout.offset)
                            .transition(.opacity.animation(.easeOut(duration: 0.16)))
                            .task(id: "\(art.imageId)-\(art.lyricSide ?? "")-\(isActive)-\(state.imageContainer != nil)-\(Int(round(transform.scale * 100)))-\(Int(round(transform.offsetX * 100)))-\(Int(round(transform.offsetY * 100)))-\(Int(canvasSize.width))x\(Int(canvasSize.height))") {
                                if isActive, !isAdjustingFrame, let uiImg = state.imageContainer?.image {
                                    onActiveImageLoaded(art, uiImg)
                                }
                            }
                    }
                }
                .pipeline(pipeline)
            }
        }
        .frame(width: canvasSize.width, height: canvasSize.height)
        .clipped()
        .ignoresSafeArea()
    }

    // MARK: - Stage Gestures (P0 Direct Pinch, P1 Long-Press Pure View / Swipe-Up, P3 Story Swipe)

    private var directPinchToFrameGesture: some Gesture {
        MagnifyGesture(minimumScaleDelta: 0.04)
            .onChanged { value in
                isDirectPinchActive = true
                onDirectPinchChanged(value.magnification)
            }
            .onEnded { _ in
                guard isDirectPinchActive else { return }
                isDirectPinchActive = false
                onDirectPinchEnded()
            }
    }

    private var longPressPureViewGesture: some Gesture {
        LongPressGesture(minimumDuration: 0.35)
            .sequenced(before: DragGesture(minimumDistance: 0))
            .updating($isHoldGestureLive) { value, state, _ in
                if case .second(true, _) = value {
                    state = true
                }
            }
            .onChanged { value in
                switch value {
                case .second(true, _):
                    if !isPureViewHoldActive {
                        isPureViewHoldActive = true
                        onLongPressPureViewChanged(true)
                    }
                default:
                    break
                }
            }
            .onEnded { _ in
                if isPureViewHoldActive {
                    isPureViewHoldActive = false
                    onLongPressPureViewChanged(false)
                }
            }
    }

    private var storyHorizontalSwipeGesture: some Gesture {
        DragGesture(minimumDistance: 14, coordinateSpace: .local)
            .onEnded { value in
                // Respect leading 20pt system edge-back buffer
                guard value.startLocation.x >= 20 else { return }
                let dx = value.translation.width
                let dy = abs(value.translation.height)
                guard abs(dx) >= 14, abs(dx) >= dy * 1.5 else { return }
                onSwipeStoryScene(dx < 0 ? 1 : -1)
            }
    }
}

/// Exclusive framing interaction overlay mounted while `isAdjustingFrame == true` (shared with `SongArtGalleryView` Quick Look).
/// Uses a single atomic `anchorTransform` snapshot with `ArtCropTransform.applyingJoint` to eliminate coordinate drift.
struct SongArtFrameEditorSurface: View {
    let art: SongArtImage
    let canvasSize: CGSize
    @Binding var draftTransform: ArtCropTransform
    var lyricSafeZone: CGRect? = nil
    var onGestureEnded: (() -> Void)? = nil

    @State private var anchorTransform: ArtCropTransform?
    @State private var activePanDelta: CGSize = .zero
    @State private var committedPanDelta: CGSize = .zero
    @State private var activeMagnification: CGFloat = 1.0
    @State private var isDragging = false
    @State private var isMagnifying = false
    @GestureState private var isGestureActive = false

    private var naturalImageSize: CGSize {
        CGSize(
            width: CGFloat(max(1, art.width ?? Int(canvasSize.width))),
            height: CGFloat(max(1, art.height ?? Int(canvasSize.height)))
        )
    }

    private func applyCombined() {
        guard let anchor = anchorTransform else { return }
        let totalPan = CGSize(
            width: committedPanDelta.width + activePanDelta.width,
            height: committedPanDelta.height + activePanDelta.height
        )
        draftTransform = anchor.applyingJoint(
            panDelta: totalPan,
            magnification: activeMagnification,
            imageSize: naturalImageSize,
            canvasSize: canvasSize
        )
    }

    private func settleIfIdle() {
        guard !isDragging && !isMagnifying else { return }
        anchorTransform = nil
        activePanDelta = .zero
        committedPanDelta = .zero
        activeMagnification = 1.0
        onGestureEnded?()
    }

    var body: some View {
        Color.black.opacity(0.001)
            .contentShape(Rectangle())
            .overlay {
                ZStack(alignment: .topLeading) {
                    RoundedRectangle(cornerRadius: 0)
                        .strokeBorder(.white.opacity(0.20), lineWidth: 1)
                        .ignoresSafeArea()

                    if let zone = lyricSafeZone, !zone.isNull, zone.width > 0.05, zone.height > 0.05 {
                        let rect = CGRect(
                            x: zone.minX * canvasSize.width,
                            y: zone.minY * canvasSize.height,
                            width: zone.width * canvasSize.width,
                            height: zone.height * canvasSize.height
                        )
                        RoundedRectangle(cornerRadius: 12, style: .continuous)
                            .stroke(
                                Color.white.opacity(0.32),
                                style: StrokeStyle(lineWidth: 1, dash: [5, 4])
                            )
                            .overlay(alignment: .topLeading) {
                                Text("歌词安全区")
                                    .font(.system(size: 10, weight: .medium))
                                    .foregroundStyle(.white.opacity(0.55))
                                    .padding(.horizontal, 8)
                                    .padding(.vertical, 4)
                            }
                            .frame(width: rect.width, height: rect.height)
                            .offset(x: rect.minX, y: rect.minY)
                    }
                }
                .allowsHitTesting(false)
            }
            .onTapGesture(count: 2) {
                withAnimation(.snappy(duration: 0.22, extraBounce: 0)) {
                    draftTransform = draftTransform.isIdentity
                        ? ArtCropTransform(scale: 1.35, offsetX: 0, offsetY: 0)
                        : .identity
                }
                onGestureEnded?()
            }
            .gesture(
                SimultaneousGesture(
                    DragGesture(minimumDistance: 1, coordinateSpace: .local)
                        .updating($isGestureActive) { _, state, _ in
                            state = true
                        }
                        .onChanged { value in
                            if anchorTransform == nil {
                                anchorTransform = draftTransform
                            }
                            isDragging = true
                            activePanDelta = value.translation
                            applyCombined()
                        }
                        .onEnded { value in
                            isDragging = false
                            committedPanDelta = CGSize(
                                width: committedPanDelta.width + value.translation.width,
                                height: committedPanDelta.height + value.translation.height
                            )
                            activePanDelta = .zero
                            settleIfIdle()
                        },
                    MagnifyGesture(minimumScaleDelta: 0.005)
                        .updating($isGestureActive) { _, state, _ in
                            state = true
                        }
                        .onChanged { value in
                            if anchorTransform == nil {
                                anchorTransform = draftTransform
                            }
                            isMagnifying = true
                            activeMagnification = value.magnification
                            applyCombined()
                        }
                        .onEnded { _ in
                            isMagnifying = false
                            draftTransform = draftTransform.clamped(imageSize: naturalImageSize, canvasSize: canvasSize)
                            settleIfIdle()
                        }
                )
            )
            .onChange(of: isGestureActive) { _, active in
                if !active {
                    isDragging = false
                    isMagnifying = false
                    anchorTransform = nil
                    activePanDelta = .zero
                    committedPanDelta = .zero
                    activeMagnification = 1.0
                    draftTransform = draftTransform.clamped(imageSize: naturalImageSize, canvasSize: canvasSize)
                }
            }
            .onDisappear {
                isDragging = false
                isMagnifying = false
                anchorTransform = nil
                activePanDelta = .zero
                committedPanDelta = .zero
                activeMagnification = 1.0
            }
    }
}

/// Calm, painterly Default Empty Song Art backdrop derived from the song's album cover & palette.
/// Uses the shared 192x192 pre-baked texture renderer (zero live radius-68 GPU blur).
struct DefaultSongArtCanvas: View {
    let palette: ArtworkPalette
    let coverArtwork: UIImage?

    var body: some View {
        AmbientCoverBackdrop(
            artwork: coverArtwork,
            palette: palette,
            moving: false,
            saturation: 0.90,
            dimTop: 0.18,
            dimMiddle: 0.26,
            dimBottom: 0.46
        )
    }
}

/// Edge legibility veil for Song Art: steady state keeps artwork 100% original color & transparent;
/// when `controlsVisible == true`, applies whisper-light edge protection strictly at top/bottom.
struct SongArtVeilGradient: View {
    let style: ArtLyricStyle
    let profile: SongArtVisualProfile
    let controlsVisible: Bool
    let canvasSize: CGSize

    var body: some View {
        ZStack {
            if controlsVisible {
                VStack(spacing: 0) {
                    LinearGradient(
                        colors: [Color.black.opacity(0.24), .clear],
                        startPoint: .top,
                        endPoint: .bottom
                    )
                    .frame(height: canvasSize.height * 0.12)

                    Spacer(minLength: 0)

                    LinearGradient(
                        colors: [.clear, Color.black.opacity(0.28)],
                        startPoint: .top,
                        endPoint: .bottom
                    )
                    .frame(height: canvasSize.height * 0.16)
                }
                .transition(.opacity)
            }
        }
        .frame(width: canvasSize.width, height: canvasSize.height)
        .allowsHitTesting(false)
        .accessibilityHidden(true)
    }
}

struct ArtLyricOverlay: View {
    let store: YinqiStore
    let style: ArtLyricStyle
    let profile: SongArtVisualProfile
    let columnHeight: CGFloat
    var dynamicCaption = false
    var onSingleTapCanvas: () -> Void = {}
    let onDoubleTapLyrics: () -> Void

    @Environment(\.accessibilityReduceMotion) private var reduceMotion
    @Environment(\.colorSchemeContrast) private var contrast
    @State private var poem: [LyricDisplayItem] = []
    @State private var activeIndex: Int?

    private var player: MusicPlayer { store.player }
    private var items: [LyricDisplayItem] { store.currentLyricItems }
    private var bottomStageInk: LyricInkTheme {
        profile.isBrightBackdrop ? .charcoalInk : profile.bottomStage.ink
    }
    private var ink: LyricInkTheme {
        style == .vertical ? profile.activeEdgeMetrics.ink : bottomStageInk
    }

    var body: some View {
        let initialResolved = LyricModel.activeIndex(in: items, atSeconds: player.position, offsetSeconds: store.lyricOffsetSeconds)
        let active = activeIndex ?? initialResolved
        let item = active.flatMap { items.indices.contains($0) ? items[$0] : nil } ?? items.first(where: \.isPlayableLine)

        Group {
            if dynamicCaption, let item {
                ZStack(alignment: .bottomLeading) {
                    switch item.kind {
                    case .line(let text, let translation, _, _, let words):
                        motionLineOverlay(item: item, text: text, translation: translation, words: words)
                            .id(item.id)
                            .transition(lineTransition)
                    case .interlude(let untilMS):
                        lyricStyledBlock { interlude(item, untilMS: untilMS).frame(width: 50, height: 29) }
                            .frame(maxWidth: .infinity, maxHeight: .infinity, alignment: .bottomLeading)
                            .id(item.id)
                            .transition(lineTransition)
                    }
                }
                .animation(reduceMotion ? nil : .easeInOut(duration: 0.20), value: item.id)
            } else if style == .vertical {
                let edgeAlignment: Alignment = profile.preferredEdge == .trailing ? .topTrailing : .topLeading
                let effectiveColumnHeight: CGFloat = store.showLyricTranslation
                    ? min(columnHeight, max(220, columnHeight - 36))
                    : columnHeight
                ZStack(alignment: edgeAlignment) {
                    Color.clear.allowsHitTesting(false)
                    if let item, case .interlude(let untilMS) = item.kind {
                        lyricStyledBlock { interlude(item, untilMS: untilMS).frame(width: 50) }
                            .transition(.opacity)
                    }
                    if !poem.isEmpty {
                        lyricStyledBlock {
                            let verses = profile.preferredEdge == .trailing
                                ? Array(poem.enumerated().reversed())
                                : Array(poem.enumerated())
                            HStack(alignment: .top, spacing: 16) {
                                ForEach(verses, id: \.element.id) { age, verse in
                                    if case .line(let text, _, _, _, let vWords) = verse.kind {
                                        Group {
                                            if age == 0, !vWords.isEmpty, verse.startMS != nil, !reduceMotion {
                                                TimelineView(.animation(paused: !player.isPlaying || reduceMotion)) { tick in
                                                    ArtVerticalText(
                                                        text: text,
                                                        color: ink.primaryColor,
                                                        maxHeight: effectiveColumnHeight,
                                                        words: vWords,
                                                        lineStartMS: verse.startMS,
                                                        nowMS: lyricTime(at: tick.date),
                                                        poemSweep: true,
                                                        pausedSettled: !player.isPlaying
                                                    )
                                                }
                                            } else {
                                                ArtVerticalText(text: text, color: ink.primaryColor, maxHeight: effectiveColumnHeight)
                                            }
                                        }
                                        .opacity(contrast == .increased ? max(0.68, ArtVerticalPoem.ageOpacities[age])
                                                 : ArtVerticalPoem.ageOpacities[age])
                                        .transition(.asymmetric(
                                            insertion: .opacity.animation(.easeOut(duration: 0.34)),
                                            removal: .opacity.animation(.easeOut(duration: 0.20))
                                        ))
                                    }
                                }
                            }
                        }
                        .transition(.opacity)
                    }
                }
                .frame(maxWidth: .infinity, maxHeight: .infinity, alignment: edgeAlignment)
                .onChange(of: active, initial: true) { _, index in
                    withAnimation(reduceMotion ? nil : .smooth(duration: 0.42)) {
                        poem = ArtVerticalPoem.columns(in: items, advancing: poem, to: index)
                    }
                }
                .onChange(of: items) {
                    poem = ArtVerticalPoem.columns(in: items, advancing: [], to: active)
                }
                .overlay(alignment: .bottomLeading) {
                    if store.showLyricTranslation,
                       let currentVerse = poem.first,
                       case .line(_, let sub, _, _, _) = currentVerse.kind,
                       let sub, !sub.isEmpty {
                        lyricStyledBlock(zoneInk: bottomStageInk) {
                            Text(verbatim: sub)
                                .font(.system(size: 14, weight: .medium))
                                .foregroundStyle(bottomStageInk.primaryColor.opacity(contrast == .increased ? 0.96 : 0.80))
                                .lineSpacing(2)
                                .lineLimit(2)
                                .fixedSize(horizontal: false, vertical: true)
                        }
                        .frame(maxWidth: .infinity, alignment: .leading)
                        .id("vsub-\(currentVerse.id)")
                        .transition(.opacity)
                    }
                }
            } else {
                ZStack(alignment: .bottomLeading) {
                    if let item {
                        lyricStyledBlock { horizontalLine(item) }
                            .id(item.id)
                            .transition(lineTransition)
                    }
                }
                .animation(reduceMotion ? nil : .easeInOut(duration: 0.20), value: item?.id)
            }
        }
        .background {
            TimelineView(.animation(minimumInterval: 1.0 / 60.0, paused: !player.isPlaying)) { tick in
                let secs = player.interpolatedPosition(at: tick.date)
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

    /// 电影字幕式「柔光聚焦跟唱」：
    /// 稳定锚定在画面下缘安全区（绝不撕裂句子甩到人物头发/脸上），逐字柔光推进 + 精致译文紧随。
    @ViewBuilder
    private func motionLineOverlay(
        item: LyricDisplayItem,
        text: String,
        translation: String?,
        words: [LyricWord]
    ) -> some View {
        let stageInk = bottomStageInk
        let isCJK = ArtPhraseSplitter.containsCJK(text)
        let lineFont: Font = isCJK
            ? LyricTypography.mincho(size: 25)
            : .system(size: 24, weight: .bold)

        TimelineView(.animation(paused: !player.isPlaying || reduceMotion)) { tick in
            let nowMS = lyricTime(at: tick.date)
            let effectiveNowMS = !player.isPlaying ? ((item.startMS ?? 0) + 60_000) : nowMS

            VStack(alignment: .leading, spacing: 7) {
                lyricStyledBlock(zoneInk: stageInk) {
                    if item.hasRuby {
                        RubyLyricFlowView(
                            segments: item.rubySegments,
                            font: lineFont,
                            fontSize: isCJK ? 25 : 24,
                            tracking: isCJK ? 0.3 : -0.35,
                            alignment: .leading,
                            color: stageInk.primaryColor,
                            rubyColor: stageInk.primaryColor.opacity(0.76),
                            words: words,
                            lineStartMS: item.startMS,
                            nowMS: effectiveNowMS,
                            isActive: true,
                            reduceMotion: reduceMotion
                        )
                    } else if words.isEmpty || item.startMS == nil || !player.isPlaying {
                        Text(verbatim: text)
                            .font(lineFont)
                            .tracking(isCJK ? 0.3 : -0.35)
                            .lineSpacing(5)
                            .foregroundStyle(stageInk.primaryColor)
                            .multilineTextAlignment(.leading)
                            .lineLimit(3)
                            .fixedSize(horizontal: false, vertical: true)
                    } else {
                        HakoniwaActiveLyricText(
                            text: text,
                            words: words,
                            lineStartMS: item.startMS,
                            lineEndMS: item.endMS,
                            nowMS: effectiveNowMS,
                            font: lineFont,
                            fontSize: isCJK ? 25 : 24,
                            tracking: isCJK ? 0.3 : -0.35,
                            lineSpacing: 5,
                            alignment: .leading,
                            ink: stageInk,
                            reduceMotion: reduceMotion,
                            showsOpticalShadows: false,
                            lineLimit: 3
                        )
                    }
                }

                if !item.backgroundVocals.isEmpty {
                    HakoniwaBackgroundVocalsStack(
                        vocals: item.backgroundVocals,
                        nowMS: effectiveNowMS,
                        isRowActive: true,
                        alignment: .leading,
                        textAlignment: .leading,
                        ink: stageInk,
                        fontSize: 14,
                        showTranslation: store.showLyricTranslation,
                        reduceMotion: reduceMotion
                    )
                }

                if store.showLyricTranslation, let translation, !translation.isEmpty {
                    lyricStyledBlock(zoneInk: stageInk) {
                        Text(verbatim: translation)
                            .font(.system(size: 14.5, weight: .medium))
                            .foregroundStyle(stageInk.primaryColor.opacity(contrast == .increased ? 0.98 : 0.84))
                            .lineSpacing(2.5)
                            .lineLimit(2)
                            .fixedSize(horizontal: false, vertical: true)
                    }
                }
            }
            .frame(maxWidth: .infinity, alignment: .leading)
        }
    }

    private func lyricStyledBlock<Content: View>(
        zoneInk: LyricInkTheme? = nil,
        @ViewBuilder content: () -> Content
    ) -> some View {
        let resolved = zoneInk ?? ink
        return content()
            .contentShape(Rectangle())
            .onTapGesture(count: 2, perform: onDoubleTapLyrics)
            .onTapGesture(count: 1, perform: onSingleTapCanvas)
            .shadow(color: shadow(0.46, for: resolved), radius: 1.8, y: 1)
            .shadow(color: shadow(0.38, for: resolved), radius: 9)
    }

    private func shadow(_ opacity: Double, for targetInk: LyricInkTheme) -> Color {
        targetInk == .charcoalInk ? targetInk.shadowColor : .black.opacity(opacity)
    }

    private var lineTransition: AnyTransition {
        let enter: AnyTransition = reduceMotion ? .opacity : .opacity.combined(with: .offset(y: 6))
        let exit: AnyTransition = reduceMotion ? .opacity : .opacity.combined(with: .offset(y: -6))
        return .asymmetric(
            insertion: enter.animation(.easeOut(duration: 0.20).delay(0.11)),
            removal: exit.animation(.easeIn(duration: 0.10))
        )
    }

    @ViewBuilder
    private func horizontalLine(_ item: LyricDisplayItem) -> some View {
        switch item.kind {
        case .line(let text, let translation, _, _, let words):
            VStack(alignment: .leading, spacing: 6) {
                if words.isEmpty || item.startMS == nil {
                    caption(text, words: [], item: item, nowMS: 0)
                } else {
                    TimelineView(.animation(paused: !player.isPlaying || reduceMotion)) { tick in
                        let nowMS = lyricTime(at: tick.date)
                        caption(text, words: words, item: item, nowMS: nowMS)
                    }
                }

                if store.showLyricTranslation, let translation, !translation.isEmpty {
                    Text(verbatim: translation)
                        .font(.system(size: 14.5, weight: .medium))
                        .foregroundStyle(ink.primaryColor.opacity(contrast == .increased ? 1 : 0.90))
                        .lineLimit(2)
                        .fixedSize(horizontal: false, vertical: true)
                }
            }
            .multilineTextAlignment(.leading)
        case .interlude(let untilMS):
            interlude(item, untilMS: untilMS)
                .frame(width: 50, height: 29)
        }
    }

    private func caption(_ text: String, words: [LyricWord], item: LyricDisplayItem, nowMS: Double) -> some View {
        HakoniwaActiveLyricText(
            text: text, words: words, lineStartMS: item.startMS, lineEndMS: item.endMS, nowMS: nowMS,
            font: .system(size: 24, weight: .bold), fontSize: 24, tracking: -0.45, lineSpacing: 4,
            alignment: .leading, ink: ink, reduceMotion: reduceMotion,
            showsOpticalShadows: false, lineLimit: 3
        )
    }

    private func interlude(_ item: LyricDisplayItem, untilMS: Double) -> some View {
        TimelineView(.animation(paused: !player.isPlaying || reduceMotion)) { tick in
            let secs = player.interpolatedPosition(at: tick.date)
            let pulse = (store.currentAudioIntel?.songID == player.current?.id)
                ? (store.currentAudioIntel?.beatPulse(at: secs) ?? 0)
                : 0
            HakoniwaInterludeDots(
                startMS: item.startMS ?? 0, untilMS: untilMS, nowMS: lyricTime(at: tick.date),
                ink: ink, dotSize: 8, color: nil,
                showsShadow: false, reduceMotion: reduceMotion,
                beatPulse: pulse
            )
        }
        .accessibilityLabel("间奏")
    }

    private func lyricTime(at date: Date) -> Double {
        ((reduceMotion ? player.position : player.interpolatedPosition(at: date)) + store.lyricOffsetSeconds) * 1000
    }
}

struct ArtVerticalText: View {
    let text: String
    let color: Color
    let maxHeight: CGFloat
    var fontSize: CGFloat = 22
    var progress: Double = 1.0
    var words: [LyricWord] = []
    var lineStartMS: Double? = nil
    var nowMS: Double = 0
    var poemSweep: Bool = false
    var pausedSettled: Bool = false

    private struct UTF16WordSpan {
        let range: Range<Int>
        let offsetMS: Double
        let durationMS: Double
    }

    private var wordSpans: [UTF16WordSpan] {
        guard !words.isEmpty, lineStartMS != nil else { return [] }
        let nsText = text as NSString
        let totalLen = nsText.length
        guard totalLen > 0 else { return [] }
        var cursor = 0
        var out: [UTF16WordSpan] = []
        out.reserveCapacity(words.count)
        for w in words {
            let wLen = (w.text as NSString).length
            guard wLen > 0 else { continue }
            while cursor < totalLen {
                let u = nsText.character(at: cursor)
                if let scalar = UnicodeScalar(u), CharacterSet.whitespacesAndNewlines.contains(scalar),
                   !(w.text.first?.isWhitespace ?? false) {
                    cursor += 1
                } else {
                    break
                }
            }
            let end = min(totalLen, cursor + wLen)
            if end > cursor {
                out.append(UTF16WordSpan(range: cursor..<end, offsetMS: w.offsetMS, durationMS: w.durationMS))
                cursor = end
            }
        }
        return out
    }

    private static let paragraphStyle: CTParagraphStyle = {
        // Core Text's default vertical advance is 48 pt. Match the 38 pt poem column pitch.
        var spacing: CGFloat = -10
        return withUnsafePointer(to: &spacing) { value in
            var setting = CTParagraphStyleSetting(
                spec: .lineSpacingAdjustment, valueSize: MemoryLayout<CGFloat>.size, value: value
            )
            return CTParagraphStyleCreate(&setting, 1)
        }
    }()

    private final class CachedVerticalLayout {
        let frame: CTFrame
        let lines: [CTLine]
        let origins: [CGPoint]
        let leadingX: CGFloat
        let width: CGFloat
        let height: CGFloat

        init(text: String, fontSize: CGFloat, maxHeight: CGFloat, color: UIColor) {
            let string = NSAttributedString(string: text, attributes: [
                NSAttributedString.Key(kCTFontAttributeName as String): LyricTypography.minchoUIFont(size: fontSize),
                NSAttributedString.Key(kCTVerticalFormsAttributeName as String): true,
                NSAttributedString.Key(kCTParagraphStyleAttributeName as String): ArtVerticalText.paragraphStyle,
                NSAttributedString.Key(kCTKernAttributeName as String): 3.5,
                NSAttributedString.Key(kCTForegroundColorAttributeName as String): color.cgColor
            ])
            let framesetter = CTFramesetterCreateWithAttributedString(string)
            let progression = [kCTFrameProgressionAttributeName: CTFrameProgression.rightToLeft.rawValue] as CFDictionary
            let path = CGPath(rect: CGRect(x: 0, y: 0, width: 160, height: maxHeight), transform: nil)
            let ctFrame = CTFramesetterCreateFrame(framesetter, CFRange(), path, progression)
            let ctLines = CTFrameGetLines(ctFrame) as! [CTLine]
            var pts = [CGPoint](repeating: .zero, count: ctLines.count)
            if !pts.isEmpty { CTFrameGetLineOrigins(ctFrame, CFRange(), &pts) }
            let leadX = (pts.last?.x ?? 0) - fontSize / 2
            let w = max(fontSize, (pts.first?.x ?? 0) - leadX + fontSize / 2)
            let h = max(fontSize, min(maxHeight, (ctLines.map { CTLineGetTypographicBounds($0, nil, nil, nil) }.max() ?? 0) + 4))
            self.frame = ctFrame
            self.lines = ctLines
            self.origins = pts
            self.leadingX = leadX
            self.width = w
            self.height = h
        }
    }

    private static let layoutCache: NSCache<NSString, CachedVerticalLayout> = {
        let c = NSCache<NSString, CachedVerticalLayout>()
        c.countLimit = 64
        return c
    }()

    private func cachedLayout() -> CachedVerticalLayout {
        let uiColor = UIColor(color)
        var r: CGFloat = 0, g: CGFloat = 0, b: CGFloat = 0, a: CGFloat = 0
        uiColor.getRed(&r, green: &g, blue: &b, alpha: &a)
        let key = "\(text)|\(Int((fontSize * 10).rounded()))|\(Int(maxHeight.rounded()))|\(Int(r * 255))_\(Int(g * 255))_\(Int(b * 255))_\(Int(a * 255))" as NSString
        if let hit = Self.layoutCache.object(forKey: key) {
            return hit
        }
        let built = CachedVerticalLayout(text: text, fontSize: fontSize, maxHeight: maxHeight, color: uiColor)
        Self.layoutCache.setObject(built, forKey: key)
        return built
    }

    var body: some View {
        let layout = cachedLayout()
        let frame = layout.frame
        let lines = layout.lines
        let origins = layout.origins
        let leadingX = layout.leadingX
        let width = layout.width
        let height = layout.height
        let pad: CGFloat = 8
        let spans = pausedSettled ? [] : wordSpans

        Canvas { context, _ in
            if let startMS = lineStartMS, !spans.isEmpty {
                let elapsed = nowMS - startMS + 35.0
                let lastEnd = spans.map { $0.offsetMS + $0.durationMS }.max() ?? 0
                if elapsed >= lastEnd + 420.0 {
                    context.withCGContext { cg in
                        cg.translateBy(x: pad - leadingX, y: pad + maxHeight)
                        cg.scaleBy(x: 1, y: -1)
                        cg.textMatrix = .identity
                        CTFrameDraw(frame, cg)
                    }
                    return
                }

                for (lineIdx, line) in lines.enumerated() {
                    let origin = origins[lineIdx]
                    let runs = CTLineGetGlyphRuns(line) as! [CTRun]
                    for run in runs {
                        let count = CTRunGetGlyphCount(run)
                        guard count > 0 else { continue }
                        var strIndices = [CFIndex](repeating: 0, count: count)
                        CTRunGetStringIndices(run, CFRange(location: 0, length: count), &strIndices)
                        for g in 0..<count {
                            let utfIdx = strIndices[g]
                            let span = spans.first { $0.range.contains(utfIdx) } ?? spans.last!
                            let subFrac = Double(max(0, utfIdx - span.range.lowerBound)) / Double(max(1, span.range.count))
                            let gStart = span.offsetMS + subFrac * (span.durationMS * 0.45)
                            let gDur = min(260.0, max(110.0, span.durationMS * 0.45))
                            let t = max(0.0, min(1.0, (elapsed - gStart) / gDur))
                            let wProg = max(0.0, min(1.0, (elapsed - span.offsetMS) / max(60.0, span.durationMS)))
                            let glow = (span.durationMS >= 950 && wProg > 0.02 && wProg < 0.99) ? sin(.pi * wProg) : 0.0

                            if poemSweep {
                                let op = 0.56 + 0.44 * (1.0 - pow(1.0 - t, 2.2))
                                var layer = context
                                layer.opacity = op
                                layer.translateBy(x: 0, y: -2.0 * t)
                                if glow > 0.04 {
                                    layer.addFilter(.shadow(color: color.opacity(0.48 * glow), radius: 8 + 8 * glow))
                                }
                                layer.withCGContext { cg in
                                    cg.translateBy(x: pad - leadingX, y: pad + maxHeight)
                                    cg.scaleBy(x: 1, y: -1)
                                    cg.textMatrix = .identity
                                    cg.textPosition = origin
                                    CTRunDraw(run, cg, CFRange(location: g, length: 1))
                                }
                            } else if t > 0.002 {
                                let remaining = pow(1.0 - t, 3)
                                var layer = context
                                layer.opacity = 1.0 - remaining
                                layer.translateBy(x: 0, y: -9.0 * remaining)
                                if remaining > 0.01 {
                                    layer.addFilter(.blur(radius: 4.2 * remaining))
                                }
                                if glow > 0.04 {
                                    layer.addFilter(.shadow(color: color.opacity(0.48 * glow), radius: 8 + 8 * glow))
                                }
                                layer.withCGContext { cg in
                                    cg.translateBy(x: pad - leadingX, y: pad + maxHeight)
                                    cg.scaleBy(x: 1, y: -1)
                                    cg.textMatrix = .identity
                                    cg.textPosition = origin
                                    CTRunDraw(run, cg, CFRange(location: g, length: 1))
                                }
                            }
                        }
                    }
                }
                return
            }

            if progress >= 0.999 {
                context.withCGContext { cg in
                    cg.translateBy(x: pad - leadingX, y: pad + maxHeight)
                    cg.scaleBy(x: 1, y: -1)
                    cg.textMatrix = .identity
                    CTFrameDraw(frame, cg)
                }
                return
            }

            let totalGlyphs = max(1, lines.reduce(0) { $0 + CTLineGetGlyphCount($1) })
            var glyphIndex = 0
            for (lineIdx, line) in lines.enumerated() {
                let origin = origins[lineIdx]
                let runs = CTLineGetGlyphRuns(line) as! [CTRun]
                for run in runs {
                    let count = CTRunGetGlyphCount(run)
                    for g in 0..<count {
                        let delay = 0.58 * Double(glyphIndex) / Double(max(1, totalGlyphs - 1))
                        let t = max(0, min(1, (progress - delay) / 0.42))
                        if t > 0.002 {
                            let remaining = pow(1 - t, 3)
                            var layer = context
                            layer.opacity = 1 - remaining
                            layer.translateBy(x: 0, y: -9 * remaining)
                            layer.addFilter(.blur(radius: 4.2 * remaining))
                            layer.withCGContext { cg in
                                cg.translateBy(x: pad - leadingX, y: pad + maxHeight)
                                cg.scaleBy(x: 1, y: -1)
                                cg.textMatrix = .identity
                                cg.textPosition = origin
                                CTRunDraw(run, cg, CFRange(location: g, length: 1))
                            }
                        }
                        glyphIndex += 1
                    }
                }
            }
        }
        .frame(width: width + pad * 2, height: height + pad * 2)
        .padding(-pad)
        .accessibilityLabel(Text(verbatim: text))
    }
}
