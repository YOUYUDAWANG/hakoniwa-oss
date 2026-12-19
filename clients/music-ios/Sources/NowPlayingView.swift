import SwiftUI

struct NowPlayingView: View {
    @Bindable var store: YinqiStore
    var onDismiss: () -> Void = {}

    @Environment(\.accessibilityReduceMotion) private var reduceMotion
    @State private var ui = NowPlayingUIState()
    @Namespace private var topBarGlassNamespace

    var body: some View {
        NowPlayingGeometryStage(
            store: store,
            ui: ui,
            topBarGlassNamespace: topBarGlassNamespace,
            onDismiss: dismissPlayer
        )
        .foregroundStyle(.white)
        .tint(.white)
        .preferredColorScheme(.dark)
        .statusBarHidden(store.preferredPlayerMode == .art && (!ui.artControlsVisible || ui.isLongPressPureView))
        .animation(reduceMotion ? nil : .easeOut(duration: 0.16), value: store.preferredPlayerMode)
        .animation(reduceMotion ? nil : .easeOut(duration: 0.16), value: store.preferredArtLyricStyle)
        .animation(reduceMotion ? nil : .easeOut(duration: 0.20), value: store.preferredArtPresentationLayout)
        .modifier(NowPlayingSheetsModifier(store: store, ui: ui))
        .modifier(NowPlayingAppearObserversModifier(store: store, ui: ui, onDismiss: dismissPlayer))
        .modifier(NowPlayingArtObserversModifier(store: store, ui: ui))
    }

    private func dismissPlayer() {
        ui.isAdjustingArtFrame = false
        ui.showsSongArtCreator = false
        ui.isCreatorExpanded = false
        onDismiss()
    }
}

private struct NowPlayingGeometryStage: View {
    @Bindable var store: YinqiStore
    @Bindable var ui: NowPlayingUIState
    let topBarGlassNamespace: Namespace.ID
    let onDismiss: () -> Void

    @Environment(\.accessibilityReduceMotion) private var reduceMotion
    @State private var dismissState = PlayerDismissDragState()
    @GestureState private var isDismissDragActive = false

    private var mode: PlayerDisplayMode { store.preferredPlayerMode }

    var body: some View {
        GeometryReader { geometry in
            let isLandscape = geometry.size.width > geometry.size.height
            let safeTop = geometry.safeAreaInsets.top
            let safeBottom = geometry.safeAreaInsets.bottom
            let safeLeading = geometry.safeAreaInsets.leading
            let safeTrailing = geometry.safeAreaInsets.trailing
            let fullCanvasSize = CGSize(
                width: max(1, geometry.size.width + safeLeading + safeTrailing),
                height: max(1, geometry.size.height + safeTop + safeBottom)
            )
            let ownMatchingArts = ui.orientationArts(store: store, isLandscape: isLandscape)
            let otherArtsCount = ui.orientationArts(store: store, isLandscape: !isLandscape).count
            let ownActiveArt = ui.activeSongArt(in: ownMatchingArts)
            let ambientArt = ownMatchingArts.isEmpty ? store.albumAmbientArt(forLandscape: isLandscape) : nil
            let displayArts = ownMatchingArts.isEmpty ? (ambientArt.map { [$0] } ?? []) : ownMatchingArts
            let displayCurrentArt = ownActiveArt ?? ambientArt
            let matchingStories = store.stories(forLandscape: isLandscape)
            let activeStory = store.activeStory(forLandscape: isLandscape)
            let activeStoryScene: SongArtStoryScene? = activeStory.flatMap { story in
                if let selected = ui.manualPinSceneNo,
                   let match = story.sortedScenes.first(where: { $0.sceneNo == selected && $0.isReady }) {
                    return match
                }
                return story.sortedScenes.first(where: \.isReady) ?? story.sortedScenes.first
            }
            let nextReadySceneURL: String? = activeStory.flatMap { story in
                store.nextReadySceneURL(in: story, after: activeStoryScene?.sceneNo ?? 0)
            }
            let renderedStyle = ui.renderedArtLyricStyle(
                store: store,
                isLandscape: isLandscape,
                hasArt: displayCurrentArt != nil || activeStoryScene != nil
            )
            let showArtControls = ui.artControlsVisible && !ui.isAdjustingArtFrame
                && !ui.isLongPressPureView && !ui.showsSongArtCreator && ui.repairingArt == nil
            let dragProgress = min(1.0, max(0.0, dismissState.offsetY / max(1, fullCanvasSize.height * 0.55)))
            let allowWholeSurfaceDismiss = !ui.isAdjustingArtFrame
                && !ui.isScrubbingProgress
                && !ui.isLongPressPureView
                && !ui.isBrowsingLyrics
                && !ui.showsSongArtCreator
                && ui.repairingArt == nil
                && mode != .lyrics
                && !(isLandscape && mode != .art)

            ZStack(alignment: .top) {
                Color.black
                    .opacity(max(0.08, 1.0 - dragProgress * 0.88))
                    .allowsHitTesting(false)

                ZStack(alignment: .top) {
                    NowPlayingBackdropView(
                        store: store,
                        ui: ui,
                        matchingArts: displayArts,
                        currentArt: displayCurrentArt,
                        ownCurrentArt: ownActiveArt,
                        activeStory: activeStory,
                        activeStoryScene: activeStoryScene,
                        nextReadySceneURL: nextReadySceneURL,
                        renderedStyle: renderedStyle,
                        showArtControls: showArtControls,
                        isLandscape: isLandscape,
                        safeTop: safeTop,
                        safeBottom: safeBottom,
                        fullCanvasSize: fullCanvasSize,
                        isVerticalDismissing: dismissState.axis == .verticalDismiss
                    )
                    .frame(width: fullCanvasSize.width, height: fullCanvasSize.height)

                    NowPlayingForegroundContent(
                        store: store,
                        ui: ui,
                        topBarGlassNamespace: topBarGlassNamespace,
                        geometrySize: geometry.size,
                        isLandscape: isLandscape,
                        safeTop: safeTop,
                        safeBottom: safeBottom,
                        safeLeading: safeLeading,
                        safeTrailing: safeTrailing,
                        fullCanvasSize: fullCanvasSize,
                        matchingArts: ownMatchingArts,
                        otherArtsCount: otherArtsCount,
                        currentArt: ownActiveArt,
                        ambientArt: ambientArt,
                        matchingStories: matchingStories,
                        activeStory: activeStory,
                        activeStoryScene: activeStoryScene,
                        renderedStyle: renderedStyle,
                        allowWholeSurfaceDismiss: allowWholeSurfaceDismiss,
                        headerDismissGesture: makeVerticalDismissGesture(containerHeight: fullCanvasSize.height),
                        onDismiss: onDismiss
                    )

                    if let toast = store.toast {
                        ToastBannerView(toast: toast, store: store, darkSurface: true)
                            .padding(.top, safeTop + 10)
                            .transition(.opacity)
                            .zIndex(40)
                    }
                }
                .frame(width: fullCanvasSize.width, height: fullCanvasSize.height)
                .animation(.easeOut(duration: 0.18), value: store.toast?.id)
                .clipShape(
                    .rect(
                        cornerRadius: dragProgress > 0.002 ? min(40, 18 + dragProgress * 22) : 0,
                        style: .continuous
                    )
                )
                .offset(y: dismissState.offsetY)
                .simultaneousGesture(
                    makeVerticalDismissGesture(
                        containerHeight: fullCanvasSize.height,
                        allowDrawerPullUp: false,
                        isDrawerOpen: ui.showsSongArtCreator
                    ),
                    isEnabled: allowWholeSurfaceDismiss
                )
            }
            .frame(width: fullCanvasSize.width, height: fullCanvasSize.height)
            .offset(x: -safeLeading, y: -safeTop)
            .onChange(of: activeStory?.id) { _, _ in
                ui.manualPinSceneNo = nil
            }
            .onAppear {
                dismissState.reset()
                ui.isAdjustingArtFrame = false
                ui.isCurrentLandscape = isLandscape
                ui.currentCanvasSize = fullCanvasSize
                ui.syncSelectedArt(for: ownMatchingArts, selectNewestIfAdded: false)
                if let song = store.player.current {
                    store.loadSongArtStories(for: song, orientation: SongArtOrientation(isLandscape: isLandscape))
                }
            }
            .onChange(of: fullCanvasSize) { _, newSize in
                ui.currentCanvasSize = newSize
            }
            .onChange(of: isDismissDragActive) { _, active in
                if !active && !dismissState.isFinishingDismiss && dismissState.offsetY > 0 {
                    withAnimation(.snappy(duration: 0.22, extraBounce: 0)) {
                        dismissState.reset()
                    }
                }
            }
            .onChange(of: isLandscape) { _, nowLandscape in
                ui.isCurrentLandscape = nowLandscape
                ui.isAdjustingArtFrame = false
                let nextArts = ui.orientationArts(store: store, isLandscape: nowLandscape)
                ui.knownArtIDs = Set(nextArts.map(\.imageId))
                ui.selectedArtID = nextArts.first?.imageId
                if let song = store.player.current {
                    store.loadSongArtStories(for: song, orientation: SongArtOrientation(isLandscape: nowLandscape))
                }
            }
            .onChange(of: ownMatchingArts.map(\.imageId)) { _, _ in
                ui.syncSelectedArt(for: ui.orientationArts(store: store, isLandscape: ui.isCurrentLandscape), selectNewestIfAdded: true)
            }
            .task(id: ui.framingPreviewToken) {
                guard ui.framingPreviewToken > 0, let art = ownActiveArt, let img = ui.activeArtUIImage else { return }
                try? await Task.sleep(for: .milliseconds(180))
                guard !Task.isCancelled else { return }
                let targetCrop = ui.isAdjustingArtFrame ? ui.draftArtCropTransform : store.artCropTransform(for: art.imageId)
                ui.analyzeActiveArt(art: art, image: img, canvasSize: fullCanvasSize, store: store, reduceMotion: reduceMotion, overrideCrop: targetCrop)
            }
        }
    }

    private func completeInteractiveDismiss(containerHeight: CGFloat) {
        ui.isAdjustingArtFrame = false
        let targetY = max(containerHeight + 80, 960)
        withAnimation(.easeOut(duration: 0.20)) {
            dismissState.offsetY = targetY
        }
        DispatchQueue.main.asyncAfter(deadline: .now() + 0.19) {
            var tx = Transaction()
            tx.disablesAnimations = true
            withTransaction(tx) {
                onDismiss()
            }
        }
    }

    private func makeVerticalDismissGesture(
        containerHeight: CGFloat,
        allowDrawerPullUp: Bool = false,
        isDrawerOpen: Bool = false
    ) -> some Gesture {
        DragGesture(minimumDistance: 10, coordinateSpace: .global)
            .updating($isDismissDragActive) { _, active, _ in
                active = true
            }
            .onChanged { value in
                guard !ui.isAdjustingArtFrame,
                      !ui.isScrubbingProgress,
                      !ui.isLongPressPureView,
                      !store.isLyricGestureActive,
                      ui.repairingArt == nil else { return }
                _ = dismissState.update(
                    translation: value.translation,
                    startLocationY: value.startLocation.y,
                    containerHeight: containerHeight,
                    allowDrawerPullUp: allowDrawerPullUp,
                    isDrawerOpen: isDrawerOpen
                )
            }
            .onEnded { value in
                if dismissState.axis == .verticalDrawerOpen || dismissState.axis == .verticalDrawerClose {
                    let outcome = dismissState.finishDrawerAction(predictedEndHeight: value.predictedEndTranslation.height)
                    switch outcome {
                    case .openDrawer:
                        ui.openCreatorOverlay(reduceMotion: reduceMotion)
                    case .closeDrawer:
                        ui.closeCreatorOverlay(reduceMotion: reduceMotion)
                    case .none:
                        break
                    }
                    return
                }
                guard dismissState.axis == .verticalDismiss else {
                    if !dismissState.isFinishingDismiss && dismissState.offsetY > 0 {
                        withAnimation(.snappy(duration: 0.22, extraBounce: 0)) {
                            dismissState.reset()
                        }
                    } else {
                        dismissState.axis = .undecided
                        dismissState.drawerOffsetY = 0
                    }
                    return
                }
                let shouldClose = dismissState.finish(
                    predictedEndHeight: value.predictedEndTranslation.height,
                    containerHeight: containerHeight
                )
                if shouldClose {
                    completeInteractiveDismiss(containerHeight: containerHeight)
                } else {
                    withAnimation(.snappy(duration: 0.22, extraBounce: 0)) {
                        dismissState.offsetY = 0
                    }
                }
            }
    }
}

private struct NowPlayingBackdropView: View {
    @Bindable var store: YinqiStore
    @Bindable var ui: NowPlayingUIState
    let matchingArts: [SongArtImage]
    let currentArt: SongArtImage?
    let ownCurrentArt: SongArtImage?
    let activeStory: SongArtStory?
    let activeStoryScene: SongArtStoryScene?
    let nextReadySceneURL: String?
    let renderedStyle: ArtLyricStyle
    let showArtControls: Bool
    let isLandscape: Bool
    let safeTop: CGFloat
    let safeBottom: CGFloat
    let fullCanvasSize: CGSize
    let isVerticalDismissing: Bool

    @Environment(\.accessibilityReduceMotion) private var reduceMotion

    var body: some View {
        let mode = store.preferredPlayerMode
        let effectiveLayout: SongArtPresentationLayout = (!isLandscape && !ui.isAdjustingArtFrame)
            ? store.preferredArtPresentationLayout
            : .cinema
        if mode == .art && effectiveLayout == .gallery {
            SongArtGalleryMatView(
                store: store,
                ui: ui,
                arts: matchingArts,
                currentArt: currentArt,
                activeStory: activeStory,
                activeStoryScene: activeStoryScene,
                lyricStyle: renderedStyle,
                showChrome: showArtControls,
                canvasSize: fullCanvasSize,
                safeTop: safeTop,
                safeBottom: safeBottom
            ) {
                ui.toggleArtControlsVisibility(reduceMotion: reduceMotion)
            }
        } else if mode == .art && effectiveLayout == .split {
            SongArtEditorialSplitView(
                store: store,
                ui: ui,
                arts: matchingArts,
                currentArt: currentArt,
                activeStory: activeStory,
                activeStoryScene: activeStoryScene,
                lyricStyle: renderedStyle,
                showChrome: showArtControls,
                canvasSize: fullCanvasSize,
                safeBottom: safeBottom
            ) {
                ui.toggleArtControlsVisibility(reduceMotion: reduceMotion)
            }
        } else if mode == .art {
            SongArtPagerStage(
                arts: matchingArts,
                selectedArtID: $ui.selectedArtID,
                pipeline: store.library.imagePipeline,
                http: store.library.http,
                palette: ui.effectivePalette(store: store),
                coverArtwork: store.player.artwork,
                canvasSize: fullCanvasSize,
                isPlaying: store.player.isPlaying,
                isAdjustingFrame: ui.isAdjustingArtFrame,
                isPagingLocked: isVerticalDismissing || ui.showsSongArtCreator || ui.repairingArt != nil,
                activeStory: activeStory,
                activeStoryScene: activeStoryScene,
                nextReadySceneURL: nextReadySceneURL,
                framingSafeZone: ui.activeArtProfile.quietestLyricZone.normalizedRect,
                draftCropTransform: $ui.draftArtCropTransform,
                cropTransformForArt: { store.artCropTransform(for: $0) },
                onActiveImageLoaded: { art, uiImage in
                    ui.analyzeActiveArt(art: art, image: uiImage, canvasSize: fullCanvasSize, store: store, reduceMotion: reduceMotion)
                },
                onActiveSceneImageLoaded: { scene, uiImage in
                    ui.analyzeActiveStoryScene(scene: scene, image: uiImage, canvasSize: fullCanvasSize, reduceMotion: reduceMotion)
                },
                onSwipeStoryScene: { delta in
                    if let activeStory {
                        ui.swipeStoryScene(delta: delta, in: activeStory, currentScene: activeStoryScene, store: store)
                    }
                },
                onDirectPinchChanged: { _ in },
                onDirectPinchEnded: {},
                onFramingGestureEnded: {
                    ui.framingPreviewToken += 1
                },
                onLongPressPureViewChanged: { active in
                    if active { ui.softHapticTrigger += 1 }
                    withAnimation(reduceMotion ? nil : .easeOut(duration: 0.12)) {
                        ui.isLongPressPureView = active
                    }
                },
                onLongPressSwipeUpMenu: {}
            ) {
                ui.toggleArtControlsVisibility(reduceMotion: reduceMotion)
            }
            .overlay {
                if !ui.isAdjustingArtFrame && !ui.isLongPressPureView {
                    SongArtVeilGradient(
                        style: renderedStyle,
                        profile: ui.activeArtProfile,
                        controlsVisible: showArtControls,
                        canvasSize: fullCanvasSize
                    )
                }
            }
        } else {
            AmbientCoverBackdrop(
                artwork: store.player.backdropArtwork ?? store.player.artwork,
                palette: ui.effectivePalette(store: store),
                moving: store.player.wantsPlayback && !reduceMotion,
                saturation: 0.90,
                dimTop: 0.20,
                dimMiddle: 0.28,
                dimBottom: 0.48
            )
        }
    }
}

private struct NowPlayingForegroundContent<HeaderGesture: Gesture>: View {
    @Bindable var store: YinqiStore
    @Bindable var ui: NowPlayingUIState
    let topBarGlassNamespace: Namespace.ID
    let geometrySize: CGSize
    let isLandscape: Bool
    let safeTop: CGFloat
    let safeBottom: CGFloat
    let safeLeading: CGFloat
    let safeTrailing: CGFloat
    let fullCanvasSize: CGSize
    let matchingArts: [SongArtImage]
    let otherArtsCount: Int
    let currentArt: SongArtImage?
    let ambientArt: SongArtImage?
    let matchingStories: [SongArtStory]
    let activeStory: SongArtStory?
    let activeStoryScene: SongArtStoryScene?
    let renderedStyle: ArtLyricStyle
    let allowWholeSurfaceDismiss: Bool
    let headerDismissGesture: HeaderGesture
    let onDismiss: () -> Void

    var body: some View {
        let mode = store.preferredPlayerMode
        let coverSide = max(180, min(geometrySize.width - 44, geometrySize.height * 0.50, 380))
        Group {
            if isLandscape && mode != .art {
                NowPlayingLandscapeSplitView(
                    store: store,
                    ui: ui,
                    size: geometrySize,
                    hasOrientationArt: !matchingArts.isEmpty,
                    onDismiss: onDismiss
                )
            } else {
                VStack(spacing: 0) {
                    let showUnifiedTopBar: Bool = {
                        if mode != .art { return true }
                        return ui.artControlsVisible && !ui.isAdjustingArtFrame
                            && !ui.isLongPressPureView && !ui.showsSongArtCreator && ui.repairingArt == nil
                    }()

                    if showUnifiedTopBar {
                        NowPlayingUnifiedTopBar(
                            store: store,
                            ui: ui,
                            topBarGlassNamespace: topBarGlassNamespace,
                            activeArt: currentArt,
                            activeStory: activeStory,
                            stories: matchingStories,
                            coverID: store.songArtCoverID(forLandscape: isLandscape),
                            inFlightCount: max(store.currentSongArtActiveJobs, store.currentSongArtQueue.count) + matchingStories.filter(\.isInFlight).count,
                            onDismiss: onDismiss
                        )
                        .highPriorityGesture(
                            headerDismissGesture,
                            isEnabled: !allowWholeSurfaceDismiss && !ui.isAdjustingArtFrame
                        )
                        .transition(.opacity)
                    }

                    switch mode {
                    case .cover:
                        NowPlayingCoverModeView(store: store, ui: ui, coverSide: coverSide)
                            .transition(.opacity)
                    case .lyrics:
                        NowPlayingLyricsModeView(store: store, ui: ui, headerDismissGesture: headerDismissGesture)
                            .transition(.opacity)
                    case .art:
                        NowPlayingArtOverlayView(
                            store: store,
                            ui: ui,
                            topBarGlassNamespace: topBarGlassNamespace,
                            isLandscape: isLandscape,
                            arts: matchingArts,
                            otherArtsCount: otherArtsCount,
                            activeArt: currentArt,
                            ambientArt: ambientArt,
                            stories: matchingStories,
                            activeStory: activeStory,
                            activeStoryScene: activeStoryScene,
                            style: renderedStyle,
                            safeTop: safeTop,
                            safeBottom: safeBottom,
                            dismissHeight: fullCanvasSize.height,
                            headerDismissEnabled: !allowWholeSurfaceDismiss && !ui.isAdjustingArtFrame,
                            headerDismissGesture: headerDismissGesture
                        )
                        .transition(.opacity)
                    }

                    if mode == .cover || (mode == .lyrics && !ui.isBrowsingLyrics) {
                        NowPlayingDockView(
                            store: store,
                            ui: ui,
                            safeBottom: safeBottom,
                            badge: ui.qualityBadge(store: store),
                            showsPlaybackModes: mode == .cover
                        ) {
                            AirPlayPicker()
                                .frame(width: 46, height: 36)
                        }
                        .fixedSize(horizontal: false, vertical: true)
                        .layoutPriority(1)
                        .transition(.opacity)
                    }
                }
            }
        }
        .frame(width: geometrySize.width, height: geometrySize.height)
        .padding(.top, safeTop)
        .padding(.bottom, safeBottom)
        .padding(.leading, safeLeading)
        .padding(.trailing, safeTrailing)
    }
}
