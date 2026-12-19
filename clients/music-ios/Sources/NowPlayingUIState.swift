import Observation
import SwiftUI

@MainActor
@Observable
final class NowPlayingUIState {
    var artControlsVisible = true
    var artIdleResetToken = 0
    var activeArtProfile: SongArtVisualProfile = .fallback
    var activeArtProfileKey: String = ""
    var activeArtProfilePixelArea: CGFloat = 0
    var currentCanvasSize: CGSize = CGSize(width: 393, height: 852)
    var activeArtUIImage: UIImage? = nil
    var selectedArtID: Int? = nil
    var knownArtIDs: Set<Int> = []
    var isCurrentLandscape = false
    var showsQueue = false
    var showsLyricCandidates = false
    var showsSongArtCreator = false
    var creatorInitialStyleKey: String? = nil
    var isCreatorExpanded = false
    var showsStoryboard = false
    var showsDefectSheet = false
    var defectSheetTargetImageID: Int? = nil
    var defectSheetTargetRating: Int = 0
    var defectSheetTargetTasteTags: [String] = []
    var defectSheetTargetDefects: [String] = []
    var defectSheetTargetIsStory: Bool = false
    var repairingArt: SongArtRepairTarget? = nil
    var pendingDeleteArt: SongArtImage? = nil
    var creationParamsArt: SongArtImage? = nil
    var showsQuickArtActions = false
    var isLongPressPureView = false
    var isStoryInputActive = false
    var isBrowsingLyrics = false
    var isTuningLyricOffset = false
    var isScrubbingProgress = false
    var isAdjustingArtFrame = false
    var draftArtCropTransform: ArtCropTransform = .identity
    var directPinchBaseTransform: ArtCropTransform? = nil
    var framingPreviewToken = 0
    var manualPinSceneNo: Int? = nil
    @ObservationIgnored var manualPinTask: Task<Void, Never>? = nil
    var hapticTrigger = 0
    var softHapticTrigger = 0

    func cycleArtLyricStyle(store: YinqiStore, reduceMotion: Bool) {
        hapticTrigger += 1
        withAnimation(reduceMotion ? nil : .snappy(duration: 0.18, extraBounce: 0)) {
            store.preferredArtLyricStyle = store.preferredArtLyricStyle.nextStyle
        }
        noteArtInteraction()
    }

    func selectArtLyricStyle(_ style: ArtLyricStyle, store: YinqiStore, reduceMotion: Bool) {
        hapticTrigger += 1
        withAnimation(reduceMotion ? nil : .snappy(duration: 0.18, extraBounce: 0)) {
            store.preferredArtLyricStyle = style
        }
        noteArtInteraction()
    }

    func openLyricsFromArt(store: YinqiStore) {
        hapticTrigger += 1
        setMode(.lyrics, store: store)
    }

    var hasAnyModalSheetOpenWithoutStore: Bool {
        showsQueue
            || showsSongArtCreator
            || showsStoryboard
            || showsDefectSheet
            || repairingArt != nil
            || creationParamsArt != nil
            || showsLyricCandidates
            || showsQuickArtActions
            || isStoryInputActive
            || isLongPressPureView
    }

    func hasAnyModalSheetOpen(store: YinqiStore) -> Bool {
        hasAnyModalSheetOpenWithoutStore
            || store.infoSong != nil
            || store.addToPlaylistSong != nil
    }

    func canAutoFadeArtControls(store: YinqiStore) -> Bool {
        ArtAutoFadePolicy.shouldAutoFade(
            isArtMode: store.preferredPlayerMode == .art,
            isPlaying: store.player.isPlaying,
            hasFailure: store.player.failure != nil,
            hasOrientationArt: !orientationArts(store: store, isLandscape: isCurrentLandscape).isEmpty
                || store.activeStory(forLandscape: isCurrentLandscape) != nil,
            hasModalOpen: hasAnyModalSheetOpen(store: store),
            isAdjustingFrame: isAdjustingArtFrame,
            isScrubbing: isScrubbingProgress
        )
    }

    func wakeArtControls(animated: Bool = true, reduceMotion: Bool = false) {
        withAnimation(animated && !reduceMotion ? .easeOut(duration: 0.12) : nil) {
            artControlsVisible = true
        }
        noteArtInteraction()
    }

    func toggleArtControlsVisibility(reduceMotion: Bool) {
        hapticTrigger += 1
        if artControlsVisible {
            withAnimation(reduceMotion ? nil : .easeOut(duration: 0.12)) {
                artControlsVisible = false
            }
        } else {
            wakeArtControls(reduceMotion: reduceMotion)
        }
    }

    func noteArtInteraction() {
        artIdleResetToken += 1
    }

    func setMode(_ next: PlayerDisplayMode, store: YinqiStore) {
        store.preferredPlayerMode = next
    }

    func orientationArts(store: YinqiStore, isLandscape: Bool) -> [SongArtImage] {
        store.songArtImages(forLandscape: isLandscape)
    }

    func activeSongArt(in list: [SongArtImage]) -> SongArtImage? {
        guard !list.isEmpty else { return nil }
        if let id = selectedArtID, let hit = list.first(where: { $0.imageId == id }) {
            return hit
        }
        return list.first
    }

    func adjacentArtID(afterRemoving imageID: Int, in list: [SongArtImage]) -> Int? {
        guard let idx = list.firstIndex(where: { $0.imageId == imageID }) else { return list.first?.imageId }
        if idx + 1 < list.count { return list[idx + 1].imageId }
        if idx > 0 { return list[idx - 1].imageId }
        return nil
    }

    func openDefectSheet(imageID: Int, rating: Int, defects: [String], tasteTags: [String] = [], isStory: Bool = false) {
        hapticTrigger += 1
        noteArtInteraction()
        defectSheetTargetImageID = imageID
        defectSheetTargetRating = rating
        defectSheetTargetTasteTags = tasteTags
        defectSheetTargetDefects = defects
        defectSheetTargetIsStory = isStory
        showsDefectSheet = true
    }

    func syncSelectedArt(for arts: [SongArtImage], selectNewestIfAdded: Bool) {
        let currentIDs = Set(arts.map(\.imageId))
        if selectNewestIfAdded && !knownArtIDs.isEmpty {
            let newlyAdded = arts.first { !knownArtIDs.contains($0.imageId) }
            if let newlyAdded {
                selectedArtID = newlyAdded.imageId
                knownArtIDs = currentIDs
                return
            }
        }
        knownArtIDs = currentIDs
        if let id = selectedArtID, currentIDs.contains(id) {
            return
        }
        selectedArtID = arts.first?.imageId
    }

    func renderedArtLyricStyle(store: YinqiStore, isLandscape: Bool, hasArt: Bool) -> ArtLyricStyle {
        switch store.preferredArtLyricStyle {
        case .caption, .pureArt: store.preferredArtLyricStyle
        case .vertical:
            !isLandscape && hasArt && ArtVerticalPoem.supports(store.currentLyricItems) ? .vertical : .caption
        }
    }

    func openCreatorOverlay(initialStyleKey: String? = nil, reduceMotion: Bool) {
        hapticTrigger += 1
        noteArtInteraction()
        showsDefectSheet = false
        repairingArt = nil
        showsQuickArtActions = false
        creatorInitialStyleKey = initialStyleKey
        withAnimation(reduceMotion ? nil : .snappy(duration: 0.22, extraBounce: 0)) {
            showsSongArtCreator = true
        }
    }

    func closeCreatorOverlay(reduceMotion: Bool) {
        withAnimation(reduceMotion ? nil : .snappy(duration: 0.22, extraBounce: 0)) {
            showsSongArtCreator = false
            isCreatorExpanded = false
            creatorInitialStyleKey = nil
        }
        noteArtInteraction()
    }
}

extension NowPlayingUIState {
    func analyzeActiveArt(
        art: SongArtImage,
        image: UIImage,
        canvasSize: CGSize,
        store: YinqiStore,
        reduceMotion: Bool,
        overrideCrop: ArtCropTransform? = nil
    ) {
        activeArtUIImage = image
        let crop = overrideCrop ?? store.artCropTransform(for: art.imageId)
        let key = SongArtAnalyzer.cacheKey(
            artID: art.imageId,
            serverLyricSide: art.lyricSide,
            crop: crop,
            canvasSize: canvasSize
        )
        // Composition & luminance are invariant between thumbnail and full-res (Vision runs at <=256px);
        // avoid re-running Vision a second time on full-res arrival to prevent chrome/lyric ink flicker.
        if activeArtProfileKey == key { return }
        activeArtProfileKey = key
        activeArtProfilePixelArea = image.size.width * image.scale * image.size.height * image.scale
        if let cached = SongArtAnalyzer.shared.cachedProfile(for: key) {
            activeArtProfile = cached
            return
        }
        Task {
            let computed = await SongArtAnalyzer.shared.analyze(
                image: image,
                cacheKey: key,
                serverLyricSide: art.lyricSide,
                crop: crop,
                canvasSize: canvasSize
            )
            guard activeArtProfileKey == key else { return }
            withAnimation(reduceMotion ? nil : .smooth(duration: 0.30)) {
                activeArtProfile = computed
            }
        }
    }

    func analyzeActiveStoryScene(
        scene: SongArtStoryScene,
        image: UIImage,
        canvasSize: CGSize,
        reduceMotion: Bool
    ) {
        let key = SongArtAnalyzer.storySceneCacheKey(
            sceneID: scene.id,
            imageID: scene.imageId,
            canvasSize: canvasSize
        )
        if activeArtProfileKey == key { return }
        activeArtProfileKey = key
        if let cached = SongArtAnalyzer.shared.cachedProfile(for: key) {
            activeArtProfile = cached
            return
        }
        Task {
            let computed = await SongArtAnalyzer.shared.analyze(
                image: image,
                cacheKey: key,
                serverLyricSide: nil,
                crop: .identity,
                canvasSize: canvasSize
            )
            guard activeArtProfileKey == key else { return }
            withAnimation(reduceMotion ? nil : .smooth(duration: 0.28)) {
                activeArtProfile = computed
            }
        }
    }

    func pinStoryScene(_ scene: SongArtStoryScene, store: YinqiStore) {
        hapticTrigger += 1
        manualPinTask?.cancel()
        manualPinTask = nil
        manualPinSceneNo = scene.sceneNo
        noteArtInteraction()
    }

    func swipeStoryScene(delta: Int, in story: SongArtStory, currentScene: SongArtStoryScene?, store: YinqiStore) {
        let ready = story.sortedScenes.filter(\.isReady)
        guard ready.count > 1 else { return }
        let currentIndex = currentScene.flatMap { cur in ready.firstIndex(where: { $0.id == cur.id }) } ?? 0
        let nextIndex = max(0, min(ready.count - 1, currentIndex + delta))
        guard nextIndex != currentIndex else { return }
        pinStoryScene(ready[nextIndex], store: store)
    }

    func jumpToStoryScene(storyID: Int, sceneNo: Int, isLandscape: Bool, store: YinqiStore) {
        guard let song = store.player.current else { return }
        store.selectActiveStory(storyID, forSong: song.id)
        showsStoryboard = false
        if store.preferredPlayerMode != .art { setMode(.art, store: store) }
        if let story = store.stories(forLandscape: isLandscape).first(where: { $0.id == storyID }),
           let scene = story.scenes.first(where: { $0.sceneNo == sceneNo && $0.isReady }) {
            pinStoryScene(scene, store: store)
        }
    }

    func exitStoryMode(forSong songID: String, store: YinqiStore, reduceMotion: Bool) {
        hapticTrigger += 1
        manualPinTask?.cancel()
        manualPinTask = nil
        manualPinSceneNo = nil
        isStoryInputActive = false
        withAnimation(reduceMotion ? nil : .easeOut(duration: 0.18)) {
            store.selectActiveStory(nil, forSong: songID)
        }
        noteArtInteraction()
        store.showToast("已退出剧情模式")
    }

    func saveArtImageToPhotos(_ art: SongArtImage, store: YinqiStore) {
        guard let fullURL = store.library.http.absoluteURL(path: art.url) else {
            store.showToast("无法获取曲绘地址")
            return
        }
        Task {
            do {
                let img = try await store.library.imagePipeline.image(for: fullURL)
                SongArtPhotoSaver.save(img) { ok in
                    store.showToast(ok ? "已保存到相册" : "保存失败，请检查相册权限")
                }
            } catch {
                store.showToast("下载原图失败，请稍后重试")
            }
        }
    }

    func effectivePalette(store: YinqiStore) -> ArtworkPalette {
        let player = store.player
        if player.artwork != nil { return player.artworkPalette }
        if let cid = player.current?.resolvedCoverID, cid.hasPrefix("demo-") {
            return ArtworkPalette.demoPalette(for: cid)
        }
        return player.artworkPalette
    }

    func qualityBadge(store: YinqiStore) -> String? {
        let player = store.player
        guard let song = player.current else { return nil }
        if let target = player.target {
            if target.variant == .saver { return "省流" }
            if song.format == "flac" { return target.source == .local ? "无损 · 本机" : "无损" }
            if target.source == .local { return "本机" }
        } else if song.format == "flac" {
            return "无损"
        }
        return nil
    }

    func criticalStatusLine(store: YinqiStore) -> String? {
        let player = store.player
        if player.sleepAfterCurrentTrack { return "本曲结束后停止" }
        if let until = player.sleepUntil {
            let mins = max(1, Int(ceil(until.timeIntervalSinceNow / 60)))
            return "\(mins) 分钟后停止"
        }
        if let radio = player.activeRadioTitle { return "电台 · \(radio)" }
        if let song = player.current, let moment = store.momentKind(for: song) {
            switch moment {
            case .cool: return "近期少推"
            case .more: return "近期多靠这类"
            case .off: break
            }
        }
        return nil
    }

    func statusLine(store: YinqiStore) -> String {
        let player = store.player
        if player.failure != nil { return "播放失败，点播放重试" }
        if player.isSeeking { return "正在跳转" }
        if player.wantsPlayback && player.isLoading { return "正在连接" }
        if player.isBuffering { return "正在缓冲" }
        if player.sleepAfterCurrentTrack { return "本曲结束后停止" }
        if let until = player.sleepUntil {
            let mins = max(1, Int(ceil(until.timeIntervalSinceNow / 60)))
            return "\(mins) 分钟后停止"
        }
        if let radio = player.activeRadioTitle { return "正在收听 · \(radio)" }
        if let song = player.current, let moment = store.momentKind(for: song) {
            switch moment {
            case .cool: return "已标记 · 近期少推"
            case .more: return "已标记 · 近期多靠这类"
            case .off: break
            }
        }
        return ""
    }
}
