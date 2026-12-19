import SwiftUI

struct NowPlayingSheetsModifier: ViewModifier {
    @Bindable var store: YinqiStore
    @Bindable var ui: NowPlayingUIState

    func body(content: Content) -> some View {
        content
            .sheet(isPresented: $ui.showsQueue) {
                QueueSheet(store: store)
                    .preferredColorScheme(.dark)
            }
            .sheet(isPresented: $ui.showsLyricCandidates) {
                if let song = store.player.current {
                    LyricCandidatesSheet(song: song, store: store)
                        .preferredColorScheme(.dark)
                }
            }
            .sheet(isPresented: $ui.showsStoryboard) {
                if let song = store.player.current {
                    SongArtStoryboardSheet(
                        song: song,
                        store: store,
                        isLandscape: ui.isCurrentLandscape,
                        onJumpToScene: { storyID, sceneNo in
                            ui.jumpToStoryScene(
                                storyID: storyID,
                                sceneNo: sceneNo,
                                isLandscape: ui.isCurrentLandscape,
                                store: store
                            )
                        }
                    )
                    .preferredColorScheme(.dark)
                }
            }
            .sheet(isPresented: $ui.showsDefectSheet, onDismiss: {
                ui.defectSheetTargetImageID = nil
            }) {
                let arts = ui.orientationArts(store: store, isLandscape: ui.isCurrentLandscape)
                let activeArt = ui.activeSongArt(in: arts)
                let targetID = ui.defectSheetTargetImageID ?? activeArt?.imageId
                let targetRating = ui.defectSheetTargetImageID != nil ? ui.defectSheetTargetRating : (activeArt?.rating ?? 0)
                let targetTaste = ui.defectSheetTargetImageID != nil ? ui.defectSheetTargetTasteTags : (activeArt?.tasteTags ?? [])
                let targetDefects = ui.defectSheetTargetImageID != nil ? ui.defectSheetTargetDefects : (activeArt?.defectTags ?? [])
                if let targetID {
                    let precomputedNextID = ui.adjacentArtID(afterRemoving: targetID, in: arts)
                    SongArtDefectSheet(
                        imageID: targetID,
                        songID: store.player.current?.id,
                        initialRating: targetRating,
                        initialTasteTags: targetTaste,
                        initialDefects: targetDefects,
                        store: store,
                        onSaved: { _, _, archived in
                            if archived && !ui.defectSheetTargetIsStory {
                                let remaining = ui.orientationArts(store: store, isLandscape: ui.isCurrentLandscape)
                                if let next = precomputedNextID, remaining.contains(where: { $0.imageId == next }) {
                                    ui.selectedArtID = next
                                } else {
                                    ui.selectedArtID = remaining.first?.imageId
                                }
                            }
                        },
                        onDismiss: {
                            ui.showsDefectSheet = false
                            ui.defectSheetTargetImageID = nil
                        }
                    )
                    .presentationDetents([.height(550), .large])
                    .presentationDragIndicator(.visible)
                } else {
                    Color.clear
                        .onAppear { ui.showsDefectSheet = false }
                }
            }
            .sheet(item: $store.infoSong) { item in
                SongInfoSheet(song: item, store: store)
                    .preferredColorScheme(.dark)
            }
            .sheet(item: $store.addToPlaylistSong) { item in
                AddToPlaylistSheet(song: item, store: store)
                    .preferredColorScheme(.dark)
            }
            .sheet(item: $ui.creationParamsArt) { art in
                SongArtCreationParamsSheet(
                    title: store.player.current?.title ?? "曲绘作品",
                    artist: store.player.current?.artist ?? "",
                    params: art.displayCreationParams
                )
                .preferredColorScheme(.dark)
                .presentationDetents([.medium, .large])
                .presentationDragIndicator(.visible)
            }
            .confirmationDialog(
                "彻底删除这张曲绘？",
                isPresented: Binding(
                    get: { ui.pendingDeleteArt != nil },
                    set: { if !$0 { ui.pendingDeleteArt = nil } }
                ),
                titleVisibility: .visible
            ) {
                Button("彻底删除", role: .destructive) {
                    if let art = ui.pendingDeleteArt, let song = store.player.current {
                        let arts = ui.orientationArts(store: store, isLandscape: ui.isCurrentLandscape)
                        let nextID = ui.adjacentArtID(afterRemoving: art.imageId, in: arts)
                        ui.selectedArtID = nextID
                        Task {
                            await store.deleteSongArtImage(art, songID: song.id)
                        }
                    }
                    ui.pendingDeleteArt = nil
                }
                Button("取消", role: .cancel) {
                    ui.pendingDeleteArt = nil
                }
            } message: {
                Text("删除后将从服务器永久移除，无法恢复。")
            }
    }
}

struct NowPlayingAppearObserversModifier: ViewModifier {
    @Bindable var store: YinqiStore
    @Bindable var ui: NowPlayingUIState
    let onDismiss: () -> Void

    @Environment(\.accessibilityReduceMotion) private var reduceMotion

    func body(content: Content) -> some View {
        content
            .onAppear {
                ui.isAdjustingArtFrame = false
                if store.openPlayerInLyricsMode {
                    ui.setMode(.lyrics, store: store)
                    store.openPlayerInLyricsMode = false
                } else if store.openPlayerInArtMode {
                    ui.setMode(.art, store: store)
                    store.openPlayerInArtMode = false
                }
                ui.wakeArtControls(animated: false, reduceMotion: reduceMotion)
                if let song = store.player.current {
                    store.ensureLyricsLoaded(for: song)
                    store.ensureSongArtLoaded(for: song)
                    store.loadSongArtStories(for: song, orientation: SongArtOrientation(isLandscape: ui.isCurrentLandscape))
                }
            }
            .onChange(of: store.player.current?.id) {
                ui.selectedArtID = nil
                ui.knownArtIDs = []
                ui.repairingArt = nil
                ui.pendingDeleteArt = nil
                ui.creationParamsArt = nil
                ui.showsQuickArtActions = false
                ui.showsSongArtCreator = false
                ui.showsDefectSheet = false
                ui.defectSheetTargetImageID = nil
                ui.showsStoryboard = false
                ui.showsLyricCandidates = false
                ui.isTuningLyricOffset = false
                ui.isScrubbingProgress = false
                ui.isCreatorExpanded = false
                ui.isAdjustingArtFrame = false
                ui.isLongPressPureView = false
                ui.manualPinTask?.cancel()
                ui.manualPinSceneNo = nil
                ui.activeArtProfile = .fallback
                ui.activeArtProfileKey = ""
                ui.activeArtProfilePixelArea = 0
                ui.activeArtUIImage = nil
                ui.wakeArtControls(animated: false, reduceMotion: reduceMotion)
                ui.isBrowsingLyrics = false
                if let song = store.player.current {
                    store.ensureLyricsLoaded(for: song)
                    store.ensureSongArtLoaded(for: song)
                    store.loadSongArtStories(for: song, orientation: SongArtOrientation(isLandscape: ui.isCurrentLandscape))
                }
            }
            .onChange(of: store.player.current == nil) { _, isEmpty in
                if isEmpty {
                    ui.isAdjustingArtFrame = false
                    ui.showsSongArtCreator = false
                    ui.isCreatorExpanded = false
                    onDismiss()
                }
            }
            .onChange(of: store.preferredPlayerMode) { _, newMode in
                ui.isAdjustingArtFrame = false
                ui.showsDefectSheet = false
                ui.showsQuickArtActions = false
                ui.isLongPressPureView = false
                if newMode != .lyrics {
                    ui.isBrowsingLyrics = false
                    ui.isTuningLyricOffset = false
                }
                if newMode == .art { ui.wakeArtControls(animated: false, reduceMotion: reduceMotion) }
            }
            .onChange(of: store.openPlayerInLyricsMode) { _, wantLyrics in
                if wantLyrics {
                    ui.setMode(.lyrics, store: store)
                    store.openPlayerInLyricsMode = false
                    if let song = store.player.current { store.ensureLyricsLoaded(for: song) }
                }
            }
            .onChange(of: store.openPlayerInArtMode) { _, wantArt in
                if wantArt {
                    ui.setMode(.art, store: store)
                    store.openPlayerInArtMode = false
                    if let song = store.player.current { store.ensureSongArtLoaded(for: song) }
                }
            }
            .onChange(of: store.pendingArtLyricSeed) { _, seed in
                guard seed != nil else { return }
                ui.setMode(.art, store: store)
                ui.openCreatorOverlay(reduceMotion: reduceMotion)
            }
    }
}

struct NowPlayingArtObserversModifier: ViewModifier {
    @Bindable var store: YinqiStore
    @Bindable var ui: NowPlayingUIState

    @Environment(\.accessibilityReduceMotion) private var reduceMotion

    func body(content: Content) -> some View {
        let canAutoFade = ui.canAutoFadeArtControls(store: store)
        return content
            .onChange(of: canAutoFade) { _, allowed in
                if !allowed && store.preferredPlayerMode == .art && !ui.artControlsVisible && !ui.isLongPressPureView {
                    ui.wakeArtControls(reduceMotion: reduceMotion)
                }
            }
            .onChange(of: ui.selectedArtID) { _, newID in
                if let newID,
                   let hit = ui.orientationArts(store: store, isLandscape: ui.isCurrentLandscape).first(where: { $0.imageId == newID }) {
                    let key = SongArtAnalyzer.cacheKey(
                        artID: hit.imageId,
                        serverLyricSide: hit.lyricSide,
                        crop: store.artCropTransform(for: hit.imageId),
                        canvasSize: ui.currentCanvasSize
                    )
                    if let cached = SongArtAnalyzer.shared.cachedProfile(for: key) {
                        ui.activeArtProfileKey = key
                        ui.activeArtProfilePixelArea = 0
                        withAnimation(reduceMotion ? nil : .smooth(duration: 0.24)) {
                            ui.activeArtProfile = cached
                        }
                    } else {
                        ui.activeArtProfileKey = ""
                        ui.activeArtProfilePixelArea = 0
                    }
                } else {
                    ui.activeArtProfile = .fallback
                    ui.activeArtProfileKey = ""
                    ui.activeArtProfilePixelArea = 0
                }
                if ui.artControlsVisible {
                    ui.noteArtInteraction()
                }
            }
            .task(id: "\(ui.artIdleResetToken)-\(canAutoFade)-\(ui.artControlsVisible)") {
                guard canAutoFade && ui.artControlsVisible else { return }
                try? await Task.sleep(for: .seconds(ArtAutoFadePolicy.idleDurationSeconds))
                guard !Task.isCancelled, ui.canAutoFadeArtControls(store: store) else { return }
                withAnimation(reduceMotion ? nil : .easeOut(duration: 0.22)) {
                    ui.artControlsVisible = false
                }
            }
            .onReceive(NotificationCenter.default.publisher(for: UIApplication.willEnterForegroundNotification)) { _ in
                if let song = store.player.current {
                    if store.currentSongArtActiveJobs > 0 || ui.orientationArts(store: store, isLandscape: ui.isCurrentLandscape).isEmpty {
                        store.refreshSongArtSilently(for: song)
                    }
                    store.refreshSongArtStoriesOnForeground()
                }
            }
            .sensoryFeedback(.impact(weight: .light), trigger: ui.hapticTrigger)
            .sensoryFeedback(.impact(flexibility: .soft), trigger: ui.softHapticTrigger)
    }
}
