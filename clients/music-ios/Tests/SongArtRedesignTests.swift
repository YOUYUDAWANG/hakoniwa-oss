import SwiftUI
#if canImport(UIKit)
import UIKit
#endif
import XCTest
@testable import Yinqi

final class SongArtRedesignTests: XCTestCase {

    // MARK: - 1. Multi-Scene Stories, Zero Dialogue Bubbles & Short Optical Transitions

    @MainActor
    func testStoryDecodingFramePickingPreloadAndZeroDialogueInvariant() throws {
        let json = """
        {
          "ok": true,
          "stories": [
            {
              "id": 42,
              "song_id": "s-story",
              "title": "星座になれたら",
              "artist": "結束バンド",
              "orientation": "portrait",
              "narrative_mode": "film",
              "narrative_label": "短篇电影",
              "dialogue_mode": "minimal",
              "style_key": "film",
              "story_title": "下北泽黄昏物语",
              "logline": "从午后排练到深夜末班电车",
              "scene_count": 4,
              "duration_ms": 240000,
              "anchor_image_id": 501,
              "status": "partial",
              "ready_count": 3,
              "scenes": [
                {"id": 1, "scene_no": 1, "summary": "反光镜前集合", "start_ms": 0, "end_ms": 60000, "transition": "dissolve", "dialogue_bubble": "走吧", "image_id": 501, "url": "/img/501", "thumb_url": "/img/501?thumb=1", "status": "ready"},
                {"id": 2, "scene_no": 2, "summary": "黄昏阶梯", "start_ms": 60000, "end_ms": 120000, "transition": "drift", "dialogue_bubble": "给你", "image_id": 502, "url": "/img/502", "thumb_url": "/img/502?thumb=1", "status": "ready"},
                {"id": 3, "scene_no": 3, "summary": "后台调音", "start_ms": 120000, "end_ms": 180000, "transition": "cut", "image_id": null, "url": "", "thumb_url": "", "status": "failed", "error": "timeout"},
                {"id": 4, "scene_no": 4, "summary": "末班电车", "start_ms": 180000, "end_ms": 240000, "transition": "breath", "image_id": 504, "url": "/img/504", "thumb_url": "/img/504?thumb=1", "status": "ready"}
              ]
            }
          ]
        }
        """.data(using: .utf8)!

        let decoded = try JSONDecoder().decode(SongArtStoriesResponse.self, from: json)
        let story = try XCTUnwrap(decoded.stories.first)
        XCTAssertEqual(story.id, 42)
        XCTAssertEqual(story.narrativeMode, .film)
        XCTAssertEqual(story.branchLabel, "主线")
        XCTAssertEqual(story.readyScenes.count, 3)
        XCTAssertTrue(story.canBranch(fromScene: 2))
        XCTAssertFalse(story.canBranch(fromScene: 3))
        XCTAssertTrue(story.canRedraw(sceneNo: 3))

        // Iron Rule #2: Zero dialogue properties exposed on Story or Scene models
        let storyPropNames = Mirror(reflecting: story).children.compactMap(\.label)
        let scenePropNames = Mirror(reflecting: story.scenes[0]).children.compactMap(\.label)
        XCTAssertFalse(storyPropNames.contains(where: { $0.lowercased().contains("dialogue") }))
        XCTAssertFalse(scenePropNames.contains(where: { $0.lowercased().contains("dialogue") }))

        // Iron Rule #2: Create story payload hardcodes dialogue_mode == "none" across all 4 modes
        let song = Song(id: "s-story", title: "星座になれたら", artist: "結束バンド", album: "結束バンド", duration: 240)
        for mode in SongArtNarrativeMode.allCases {
            let payload = MusicHTTP.makeStoryCreatePayload(song: song, orientation: "portrait", narrativeMode: mode, styleKey: "film")
            XCTAssertEqual(payload["dialogue_mode"] as? String, "none", "Mode \(mode) must hardcode dialogue_mode=none")
            XCTAssertEqual(payload["orientation"] as? String, "portrait")
        }

        // Iron Rule #5: All story transitions are crisp optical fades <= 0.30s (zero slow Ken Burns/drift)
        for transition in SongArtStoryTransition.allCases {
            XCTAssertLessThanOrEqual(transition.duration, 0.30, "Transition \(transition) exceeds 0.30s cap")
            XCTAssertGreaterThanOrEqual(transition.duration, 0.10)
        }
        XCTAssertEqual(SongArtStoryTransition.cut.duration, 0.12, accuracy: 0.001)
        XCTAssertEqual(SongArtStoryTransition.dissolve.duration, 0.26, accuracy: 0.001)
        XCTAssertEqual(SongArtStoryTransition.drift.duration, 0.26, accuracy: 0.001)
        XCTAssertEqual(SongArtStoryTransition.breath.duration, 0.30, accuracy: 0.001)

        // Frame picking: decoupled from playback timestamps; honors selected scene or defaults to first ready scene
        let store = YinqiStore(database: try LibraryDatabase(), enableNetworkMonitor: false)
        XCTAssertEqual(store.pickStoryFrame(in: story, atTimeMs: 15_000)?.sceneNo, 1)
        XCTAssertEqual(store.pickStoryFrame(in: story, atTimeMs: 210_000)?.sceneNo, 1)
        // Explicit scene selection stays stable regardless of audio timestamp; failed scene falls back to first ready
        XCTAssertEqual(store.pickStoryFrame(in: story, atTimeMs: 15_000, manualPinSceneNo: 2)?.sceneNo, 2)
        XCTAssertEqual(store.pickStoryFrame(in: story, atTimeMs: 15_000, manualPinSceneNo: 3)?.sceneNo, 1)
        XCTAssertEqual(store.pickStoryFrame(in: story, atTimeMs: 15_000, manualPinSceneNo: 4)?.sceneNo, 4)
        // Preload skips failed scene 3 and wraps around from scene 4 -> scene 1
        XCTAssertEqual(store.nextReadySceneURL(in: story, after: 2), "/img/504")
        XCTAssertEqual(store.nextReadySceneURL(in: story, after: 4), "/img/501")
    }

    // MARK: - 2. Queue Decoding, Optimistic Cancel & 4-Tuple Song-Switch Isolation

    @MainActor
    func testQueueDecodingCancelAndFourTupleSongSwitchIsolation() async throws {
        let imagesJSON = """
        {
          "ok": true,
          "images": [
            {"image_id": 801, "url": "/img/801", "width": 852, "height": 1846, "orientation": "portrait", "style_key": "film", "style_label": "胶片水彩", "is_cover": true, "archived": false}
          ],
          "portrait_cover_image_id": 801,
          "archived_count": 3,
          "active_jobs": 2,
          "queue": [
            {"id": "job-10", "client_token": "opt-abc", "kind": "atelier", "song_id": "song-a", "variant": "song-preset.film", "label": "胶片水彩 · 单张", "count": 1, "note": "黄昏", "state": "running", "orientation": "portrait"},
            {"id": "sb-11", "client_token": "opt-def", "kind": "storyboarding", "song_id": "song-a", "variant": "song-preset.bonnard", "label": "色粉斑驳点彩", "count": 1, "note": "", "state": "storyboarding", "orientation": "portrait"}
          ]
        }
        """.data(using: .utf8)!

        let res = try JSONDecoder().decode(SongArtImagesResponse.self, from: imagesJSON)
        XCTAssertEqual(res.archivedCount, 3)
        XCTAssertEqual(res.queue.count, 2)
        XCTAssertEqual(res.queue[0].stateLabel, "绘制中")
        XCTAssertEqual(res.queue[1].stateLabel, "构思分镜")
        XCTAssertEqual(res.images.first?.styleKey, "film")
        XCTAssertEqual(res.images.first?.isCover, true)

        let store = YinqiStore(database: try LibraryDatabase(), enableNetworkMonitor: false)
        store.currentSongArtSongID = "song-a"
        // Push optimistic item with matching clientToken; applySongArtResponse deduplicates it
        let dupOpt = SongArtQueueItem(id: "opt-abc", clientToken: "opt-abc", songId: "song-a", label: "胶片水彩 · 单张", state: "storyboarding")
        let extraOpt = SongArtQueueItem(id: "opt-local-only", clientToken: "opt-local-only", songId: "song-a", label: "本地占位", state: "storyboarding")
        store.pushOptimisticQueueItem(dupOpt, forSongID: "song-a")
        store.pushOptimisticQueueItem(extraOpt, forSongID: "song-a")
        store.applySongArtResponse(res)

        XCTAssertEqual(store.currentSongArtArchivedCount, 3)
        XCTAssertEqual(store.currentSongArtQueue.map(\.id), ["job-10", "sb-11", "opt-local-only"])

        // Cancel optimistic item removes it immediately
        _ = await store.cancelSongArtQueueItem(extraOpt)
        XCTAssertFalse(store.currentSongArtQueue.contains(where: { $0.id == "opt-local-only" }))

        // 4-tuple song-switch isolation: response for song-a arriving after switching to song-b MUST NOT contaminate song-b
        let storyA = SongArtStory(id: 701, songId: "song-a", orientation: "portrait", status: .generating, scenes: [])
        let storyB = SongArtStory(id: 702, songId: "song-b", orientation: "portrait", status: .ready, scenes: [])
        let landscapeB = SongArtStory(id: 703, songId: "song-b", orientation: "landscape", status: .ready, scenes: [])

        store.currentSongArtSongID = "song-b"
        XCTAssertTrue(store.applySongArtStories([storyB, landscapeB], forSongID: "song-b", orientation: .portrait))
        XCTAssertEqual(store.currentPortraitStories.map(\.id), [702], "Portrait slot must strictly filter out landscape story")

        let staleTuple = SongArtIsolationTuple(songID: "song-a", orientation: .portrait, clientToken: "opt-abc", storyID: 701)
        XCTAssertFalse(staleTuple.matches(currentSongID: "song-b", currentOrientation: .portrait))
        let accepted = await store.pollSongArtStoriesOnce(tuple: staleTuple) { _, _ in [storyA] }
        XCTAssertFalse(accepted)
        XCTAssertEqual(store.currentPortraitStories.map(\.id), [702], "Stale poll from song-a must never overwrite song-b")
    }

    // MARK: - 3. 13 Curated Styles × 4 Families, Outfit Chips, Idea Generator & Gallery/Rules/Deck Models

    @MainActor
    func testStyleFamiliesOutfitChipsIdeaGeneratorAndExtendedModels() throws {
        let grouped = SongArtStyleFamily.grouped(from: [])
        XCTAssertEqual(grouped.count, 4)
        let allKeys = grouped.flatMap { $0.styles.map(\.key) }
        XCTAssertEqual(allKeys.count, 13)
        XCTAssertEqual(Set(allKeys).count, 13)
        XCTAssertEqual(SongArtStyleFamily.family(forKey: "film"), .filmAnime)
        XCTAssertEqual(SongArtStyleFamily.family(forKey: "editorial"), .paperBook)
        XCTAssertEqual(SongArtStyleFamily.family(forKey: "oil"), .sketchPointillism)
        XCTAssertEqual(SongArtStyleFamily.family(forKey: "shinhanga"), .printEastern)
        XCTAssertEqual(SongArtStyleFamily.label(forKey: "shinhanga"), "新版画木刻")
        XCTAssertEqual(SongArtStyleFamily.family(forKey: "bonnard"), .sketchPointillism)

        // 6 outfit levels: original (nil chipKey) + 5 director chips
        XCTAssertEqual(SongArtOutfitChip.allCases.count, 6)
        XCTAssertNil(SongArtOutfitChip.original.chipKey)
        XCTAssertEqual(SongArtOutfitChip.allCases.compactMap(\.chipKey).count, 5)
        XCTAssertEqual(SongArtShotChip.allCases.count, 6)

        // Pure on-device idea generator (zero network)
        let song = Song(id: "s1", title: "青春コンプレックス", artist: "結束バンド", album: "結束バンド")
        for kind in SongArtIdeaKind.allCases {
            let draft = SongArtIdeaGenerator.generate(kind: kind, catalog: .fallbackDemo, favorites: ["伊地知虹夏"], song: song)
            XCTAssertFalse(draft.prompt.isEmpty)
            XCTAssertFalse(draft.styleKey.isEmpty)
            XCTAssertEqual(draft.isBlindMystery, kind == .mystery)
        }

        // Gallery facets + pagination + rating local sync
        let galleryJSON = """
        {
          "items": [
            {"image_id": 301, "song_id": "s1", "title": "青春コンプレックス", "artist": "結束バンド", "album": "結束バンド", "url": "/img/301", "width": 852, "height": 1846, "orientation": "portrait", "style_key": "film", "style_label": "胶片水彩", "starred": false, "archived": false, "is_cover": true, "song_image_count": 4}
          ],
          "total": 45,
          "next_offset": 30,
          "facets": {
            "counts": {"all": 45, "starred": 12, "archived": 3, "landscape": 10, "portrait": 35},
            "albums": [{"album_id": "al1", "album": "結束バンド", "artist": "結束バンド", "count": 8}],
            "artists": [{"artist": "結束バンド", "count": 12}],
            "styles": [{"style_key": "film", "style_label": "胶片水彩", "count": 15}]
          }
        }
        """.data(using: .utf8)!
        let galleryRes = try JSONDecoder().decode(SongArtGalleryResponse.self, from: galleryJSON)
        XCTAssertEqual(galleryRes.total, 45)
        XCTAssertEqual(galleryRes.nextOffset, 30)
        XCTAssertEqual(galleryRes.facets?.counts.portrait, 35)
        XCTAssertEqual(galleryRes.items.first?.songImageCount, 4)
        XCTAssertEqual(galleryRes.items.first?.isCover, true)

        let store = YinqiStore(database: try LibraryDatabase(), enableNetworkMonitor: false)
        store.isDemoMode = true
        store.songArtGallery = galleryRes.items
        store.applySongArtResponse(SongArtImagesResponse(images: [galleryRes.items[0].asSongArtImage]))
        store.updateSongArtRating(imageID: 301, rating: 5, songID: "s1")
        XCTAssertEqual(store.currentPortraitSongArtImages.first?.rating, 5)
        XCTAssertEqual(store.currentPortraitSongArtImages.first?.starred, true)
        XCTAssertEqual(store.songArtGallery.first?.starred, true)
        store.updateSongArtRating(imageID: 301, rating: 2, songID: "s1")
        XCTAssertEqual(store.currentPortraitSongArtImages.first?.starred, false)
        XCTAssertEqual(store.songArtGallery.first?.starred, false)

        // Rules payload & Album fill summary
        let rules = SongArtRulesConfig(autoFavorites: true, autoAll: false, autoAfter: 15, everywhere: false, keep: true, moment: true, albumReuse: true)
        let rulesPayload = rules.toPayload()
        XCTAssertEqual(rulesPayload["auto_after"] as? Int, 15)
        XCTAssertEqual(rulesPayload["album_reuse"] as? Bool, true)
        let fill = SongArtAlbumFillResponse(ok: true, albumId: "al1", queued: 6, remaining: 2, totalTracks: 10)
        XCTAssertEqual(fill.toastSummary, "已排队 6 首，余 2 首")
    }
}

extension SongArtRedesignTests {
    // MARK: - 4. Bidirectional PlayerDismissDragState & Joint ArtCropTransform

    #if os(iOS)
    func testBidirectionalPlayerDismissDragStateAndDrawerAntiBleed() {
        // 1) Legacy dismiss behavior preserved: 18pt reversible hysteresis window
        var dismissState = PlayerDismissDragState()
        XCTAssertEqual(dismissState.update(translation: CGSize(width: 8, height: 10)), 0)
        XCTAssertEqual(dismissState.axis, .undecided, "Inside 18pt hysteresis window axis must remain undecided")
        // Reversing to vertical down after >18pt locks .verticalDismiss
        XCTAssertEqual(dismissState.update(translation: CGSize(width: 6, height: 42)), 42)
        XCTAssertEqual(dismissState.axis, .verticalDismiss)
        XCTAssertTrue(dismissState.finish(predictedEndHeight: 260, containerHeight: 852))
        XCTAssertTrue(dismissState.isFinishingDismiss)

        // 2) Bottom-edge pull-up within 64pt opens creator drawer and NEVER triggers player dismiss
        var pullUpState = PlayerDismissDragState()
        let off = pullUpState.update(
            translation: CGSize(width: 2, height: -48),
            startLocationY: 820,
            containerHeight: 852,
            allowDrawerPullUp: true,
            isDrawerOpen: false
        )
        XCTAssertEqual(off, 0, "Pull-up must not shift player dismiss offsetY")
        XCTAssertEqual(pullUpState.axis, .verticalDrawerOpen)
        XCTAssertEqual(pullUpState.finishDrawerAction(predictedEndHeight: -120), .openDrawer)
        XCTAssertFalse(pullUpState.isFinishingDismiss)

        // 3) Pull-down while creator drawer is open MUST close drawer only and NEVER bleed into player dismiss
        var openDrawerState = PlayerDismissDragState()
        let bleedOffset = openDrawerState.update(
            translation: CGSize(width: 4, height: 90),
            startLocationY: 500,
            containerHeight: 852,
            allowDrawerPullUp: true,
            isDrawerOpen: true
        )
        XCTAssertEqual(bleedOffset, 0, "Pulling down while drawer is open must never move player dismiss offset")
        XCTAssertEqual(openDrawerState.axis, .verticalDrawerClose)
        // Even if finish() is checked, it must return false (never dismiss player)
        var bleedCheck = openDrawerState
        XCTAssertFalse(bleedCheck.finish(predictedEndHeight: 350, containerHeight: 852))
        XCTAssertEqual(openDrawerState.finishDrawerAction(predictedEndHeight: 160), .closeDrawer)

        // 4) Non-bottom pull-up does not falsely lock drawer open
        var midSwipeUp = PlayerDismissDragState()
        _ = midSwipeUp.update(
            translation: CGSize(width: 2, height: -48),
            startLocationY: 400,
            containerHeight: 852,
            allowDrawerPullUp: true,
            isDrawerOpen: false
        )
        XCTAssertEqual(midSwipeUp.axis, .ignored)
    }
    #endif

    func testArtCropTransformJointTransactionZeroDriftAndFullBleed() {
        let imgSize = CGSize(width: 852, height: 1846)
        let canvasSize = CGSize(width: 390, height: 844)
        let anchor = ArtCropTransform(scale: 1.4, offsetX: 0.25, offsetY: -0.2)

        // Joint zoom + pan computed from one anchor snapshot
        let moved = anchor.applyingJoint(
            panDelta: CGSize(width: -40, height: 60),
            magnification: 1.35,
            imageSize: imgSize,
            canvasSize: canvasSize
        )
        XCTAssertEqual(moved.scale, 1.4 * 1.35, accuracy: 0.001)
        XCTAssertTrue((-1.0...1.0).contains(moved.offsetX))
        XCTAssertTrue((-1.0...1.0).contains(moved.offsetY))

        // Extreme magnification + pan stays clamped and mathematically guarantees full bleed (no black borders)
        let extreme = anchor.applyingJoint(
            panDelta: CGSize(width: 99_999, height: -99_999),
            magnification: 10.0,
            imageSize: imgSize,
            canvasSize: canvasSize
        )
        XCTAssertEqual(extreme.scale, ArtCropTransform.maxScale, accuracy: 0.001)
        XCTAssertEqual(extreme.offsetX, 1.0, accuracy: 0.001)
        XCTAssertEqual(extreme.offsetY, -1.0, accuracy: 0.001)
        let layout = extreme.layout(imageSize: imgSize, canvasSize: canvasSize)
        XCTAssertGreaterThanOrEqual(layout.renderedSize.width, canvasSize.width - 0.5)
        XCTAssertGreaterThanOrEqual(layout.renderedSize.height, canvasSize.height - 0.5)
        XCTAssertLessThanOrEqual(abs(layout.offset.width), layout.maxPan.width + 0.5)
        XCTAssertLessThanOrEqual(abs(layout.offset.height), layout.maxPan.height + 0.5)

        // Zero-delta magnification=1.0 reproduces anchor without drift
        let unchanged = anchor.applyingJoint(
            panDelta: .zero,
            magnification: 1.0,
            imageSize: imgSize,
            canvasSize: canvasSize
        )
        XCTAssertEqual(unchanged.scale, anchor.scale, accuracy: 0.001)
        XCTAssertEqual(unchanged.offsetX, anchor.offsetX, accuracy: 0.001)
        XCTAssertEqual(unchanged.offsetY, anchor.offsetY, accuracy: 0.001)
    }

    // MARK: - 5. Repair Chips Append / Toggle Without Overwriting User Input

    #if os(iOS)
    func testSongArtRepairChipsAppendAndTogglePreservesUserText() {
        XCTAssertEqual(SongArtRepairChip.presets.count, 5)
        XCTAssertTrue(SongArtRepairChip.presets.contains(where: { $0.label == "头大/比例" }))

        let handChip = SongArtRepairChip.presets[0]
        let headChip = SongArtRepairChip.presets[4]

        // Appending onto existing hand-written text preserves user note
        let userText = "背景路灯偏暗请调暖"
        let afterFirst = SongArtRepairChip.appendChip(handChip, to: userText)
        XCTAssertTrue(afterFirst.hasPrefix(userText))
        XCTAssertTrue(afterFirst.contains(handChip.prompt))

        // Re-appending the same chip deduplicates instead of duplicating
        let afterDup = SongArtRepairChip.appendChip(handChip, to: afterFirst)
        XCTAssertEqual(afterDup, afterFirst)

        // Appending a second chip keeps both user text and first chip
        let afterSecond = SongArtRepairChip.appendChip(headChip, to: afterFirst)
        XCTAssertTrue(afterSecond.contains(userText))
        XCTAssertTrue(afterSecond.contains(handChip.prompt))
        XCTAssertTrue(afterSecond.contains(headChip.prompt))

        // Toggling off first chip removes only that chip and retains user text + second chip
        let afterToggleOff = SongArtRepairChip.toggleChip(handChip, in: afterSecond)
        XCTAssertTrue(afterToggleOff.contains(userText))
        XCTAssertFalse(afterToggleOff.contains(handChip.prompt))
        XCTAssertTrue(afterToggleOff.contains(headChip.prompt))
    }

    // MARK: - 6. PinPix 3-Column Borderless Shortest-Column Masonry Layout

    @MainActor
    func testPinPixMasonryLayoutThreeColumnShortestColumnPlacement() throws {
        // 6 mixed portrait & landscape heights laid out into 3 columns @ 390pt with 4pt spacing
        let itemHeights: [CGFloat] = [200, 120, 160, 100, 180, 90]
        // Expected shortest-column trace:
        // col heights start [0, 0, 0]
        // #0 (200) -> col 0 => [204, 0, 0]
        // #1 (120) -> col 1 => [204, 124, 0]
        // #2 (160) -> col 2 => [204, 124, 164]
        // #3 (100) -> col 1 (shortest=124) => [204, 228, 164]
        // #4 (180) -> col 2 (shortest=164) => [204, 228, 348]
        // #5 (90)  -> col 0 (shortest=204) => [298, 228, 348]
        // Final height = max(298, 228, 348) - 4 = 344
        let colWidth: CGFloat = (390.0 - 8.0) / 3.0
        let specs: [(id: Int, aspectRatio: CGFloat)] = itemHeights.enumerated().map { idx, h in
            (id: idx + 1, aspectRatio: colWidth / h)
        }
        var engine = PinPixMasonryLayoutEngine(columns: 3, spacing: 4, horizontalInset: 0)
        engine.compute(specs: specs, containerWidth: 390, topPadding: 0)

        XCTAssertEqual(engine.contentSize.width, 390, accuracy: 1.0)
        XCTAssertEqual(engine.contentSize.height, 344, accuracy: 1.5, "Shortest-column 3-col masonry total height must equal 344pt")
        XCTAssertEqual(engine.items.count, 6)
        XCTAssertEqual(engine.items[3].frame.minX, colWidth + 4, accuracy: 1.5, "Item 3 should fill shortest column 1")
        XCTAssertEqual(engine.items[3].frame.minY, 124, accuracy: 1.5)
        XCTAssertEqual(engine.items[4].frame.minX, (colWidth + 4) * 2, accuracy: 1.5, "Item 4 should fill shortest column 2")
        XCTAssertEqual(engine.items[5].frame.minX, 0, accuracy: 1.5, "Item 5 should fill shortest column 0")
        XCTAssertEqual(engine.items[5].frame.minY, 204, accuracy: 1.5)
    }

    // MARK: - 7. iOS Simulator Story Mode & Failed-Story Recovery Snapshots

    @MainActor
    func testStoryModeAndFailedStoryRecoverySimulatorSnapshots() async throws {
        let store = YinqiStore(database: try LibraryDatabase(), enableNetworkMonitor: false)
        store.activateDemoData()
        guard let song = store.player.current else {
            XCTFail("Expected demo song")
            return
        }
        store.currentSongArtSongID = song.id

        // Generate 2 crisp local synthetic PNGs (dark dusk & bright morning) for zero-network rendering
        let tmpDir = FileManager.default.temporaryDirectory.appendingPathComponent("yinqi-ios-story-shots-\(UUID().uuidString)")
        try FileManager.default.createDirectory(at: tmpDir, withIntermediateDirectories: true)
        defer { try? FileManager.default.removeItem(at: tmpDir) }

        func writeGradientPNG(name: String, top: UIColor, bottom: UIColor) throws -> URL {
            let size = CGSize(width: 540, height: 1170)
            let renderer = UIGraphicsImageRenderer(size: size)
            let img = renderer.image { ctx in
                let colors = [top.cgColor, bottom.cgColor] as CFArray
                if let grad = CGGradient(colorsSpace: CGColorSpaceCreateDeviceRGB(), colors: colors, locations: [0, 1]) {
                    ctx.cgContext.drawLinearGradient(grad, start: .zero, end: CGPoint(x: 0, y: size.height), options: [])
                }
            }
            let url = tmpDir.appendingPathComponent(name)
            try XCTUnwrap(img.pngData()).write(to: url)
            return url
        }

        let darkURL = try writeGradientPNG(
            name: "scene_dark.png",
            top: UIColor(red: 0.11, green: 0.14, blue: 0.24, alpha: 1),
            bottom: UIColor(red: 0.68, green: 0.44, blue: 0.25, alpha: 1)
        )
        let lightURL = try writeGradientPNG(
            name: "scene_light.png",
            top: UIColor(red: 0.95, green: 0.94, blue: 0.90, alpha: 1),
            bottom: UIColor(red: 0.76, green: 0.84, blue: 0.92, alpha: 1)
        )

        let readyStory = SongArtStory(
            id: 8101,
            songId: song.id,
            title: song.title,
            artist: song.artist,
            orientation: "portrait",
            narrativeMode: .film,
            narrativeLabel: "短篇电影",
            styleKey: "film",
            storyTitle: "花鳥風月 · 四幕夜曲",
            logline: "黄昏到破晓的四幕独立分镜",
            sceneCount: 4,
            durationMs: 306_000,
            anchorImageId: 9101,
            status: .partial,
            readyCount: 3,
            scenes: [
                SongArtStoryScene(id: 1, sceneNo: 1, summary: "黄昏天台，逆光里望向第一颗亮星", imageId: 9101, url: darkURL.absoluteString, thumbUrl: darkURL.absoluteString, status: .ready),
                SongArtStoryScene(id: 2, sceneNo: 2, summary: "街灯映出微雨轨迹", imageId: 9102, url: lightURL.absoluteString, thumbUrl: lightURL.absoluteString, status: .ready),
                SongArtStoryScene(id: 3, sceneNo: 3, summary: "第三幕生成失败，点按即可重试", status: .failed, error: "网关短暂超时"),
                SongArtStoryScene(id: 4, sceneNo: 4, summary: "晴空破晓，柔和亮底高对比验证帧", imageId: 9104, url: lightURL.absoluteString, thumbUrl: lightURL.absoluteString, status: .ready)
            ]
        )
        let failedStory = SongArtStory(
            id: 8102,
            songId: song.id,
            title: song.title,
            artist: song.artist,
            orientation: "portrait",
            narrativeMode: .film,
            narrativeLabel: "短篇电影",
            styleKey: "watercolor",
            storyTitle: "导演超时失败样本",
            sceneCount: 4,
            durationMs: 306_000,
            status: .failed,
            error: "导演文字模型响应超时，未生成分镜",
            userNote: "雨夜与霓虹",
            readyCount: 0,
            scenes: []
        )

        store.demoStoriesBySong[song.id] = [readyStory, failedStory]
        store.applySongArtStories([readyStory, failedStory], forSongID: song.id, orientation: .portrait)
        XCTAssertNil(store.activeStory(forLandscape: false), "Applying stories must NOT auto-enter story mode")

        // Manual enter story mode
        store.selectActiveStory(readyStory.id, forSong: song.id)
        XCTAssertEqual(store.activeStory(forLandscape: false)?.id, readyStory.id)
        store.preferredPlayerMode = .art

        func renderView<V: View>(_ view: V, size: CGSize, style: UIUserInterfaceStyle, filename: String) async throws {
            let host = UIHostingController(rootView: view)
            host.overrideUserInterfaceStyle = style
            let window: UIWindow
            if let scene = UIApplication.shared.connectedScenes.compactMap({ $0 as? UIWindowScene }).first {
                window = UIWindow(windowScene: scene)
                window.frame = CGRect(origin: .zero, size: size)
            } else {
                window = UIWindow(frame: CGRect(origin: .zero, size: size))
            }
            window.overrideUserInterfaceStyle = style
            window.windowLevel = .alert + 1
            window.rootViewController = host
            window.makeKeyAndVisible()
            host.view.frame = window.bounds
            host.view.setNeedsLayout()
            host.view.layoutIfNeeded()
            try await Task.sleep(for: .milliseconds(350))

            let renderer = UIGraphicsImageRenderer(size: size)
            let image = renderer.image { _ in
                window.drawHierarchy(in: window.bounds, afterScreenUpdates: true)
            }
            window.isHidden = true
            XCTAssertGreaterThan(image.size.width, 300)
            XCTAssertGreaterThan(image.size.height, 100)

            if let dir = ProcessInfo.processInfo.environment["TEST_RUNNER_YINQI_IOS_SHOT_DIR"]
                ?? ProcessInfo.processInfo.environment["YINQI_IOS_SHOT_DIR"] {
                let outURL = URL(fileURLWithPath: dir).appendingPathComponent(filename)
                try XCTUnwrap(image.pngData()).write(to: outURL)
            }
        }

        let phoneSize = CGSize(width: 393, height: 852)

        // 1. iOS NowPlayingView in active story mode (dark)
        try await renderView(
            NowPlayingView(store: store, onDismiss: {}),
            size: phoneSize,
            style: .dark,
            filename: "ios-nowplaying-story-dark.png"
        )

        // 2. iOS StoryboardSheet showing partial story (3 ready + 1 failed scene with inline retry)
        try await renderView(
            SongArtStoryboardSheet(song: song, store: store, isLandscape: false, onJumpToScene: { _, _ in }),
            size: phoneSize,
            style: .dark,
            filename: "ios-storyboard-partial-dark.png"
        )

        // 3. iOS StoryboardSheet showing empty failed story recovery state (light mode contrast check)
        store.selectActiveStory(failedStory.id, forSong: song.id)
        try await renderView(
            SongArtStoryboardSheet(song: song, store: store, isLandscape: false, onJumpToScene: { _, _ in }),
            size: phoneSize,
            style: .light,
            filename: "ios-storyboard-failed-light.png"
        )

        // 4. iOS SongArtStoryTrackView on bright/light backdrop for failed story (shows rose bars + 重试 + 退出)
        try await renderView(
            ZStack {
                Color(red: 0.96, green: 0.95, blue: 0.92).ignoresSafeArea()
                SongArtStoryTrackView(
                    story: failedStory,
                    activeScene: nil,
                    controlsVisible: true,
                    isBrightBackdrop: true,
                    store: store,
                    onJumpToScene: { _ in },
                    onExitStory: {}
                )
            },
            size: CGSize(width: 393, height: 140),
            style: .light,
            filename: "ios-storytrack-failed-light.png"
        )

        // Manual exit story mode & verify cleanup
        store.selectActiveStory(nil, forSong: song.id)
        XCTAssertNil(store.activeStory(forLandscape: false))
        XCTAssertTrue(store.dismissedStorySongIDs.contains(song.id))
    }

    @MainActor
    func testLyricTransitionPhasesAndRealArtStoryMode() async throws {
        let store = YinqiStore(database: try LibraryDatabase(), enableNetworkMonitor: false)
        store.activateDemoData()
        guard let song = store.player.current else {
            XCTFail("Expected demo song")
            return
        }
        store.currentSongArtSongID = song.id

        let realArtDir = ProcessInfo.processInfo.environment["TEST_RUNNER_YINQI_REAL_ART_DIR"]
            ?? ProcessInfo.processInfo.environment["YINQI_REAL_ART_DIR"]
        let shotDir = ProcessInfo.processInfo.environment["TEST_RUNNER_YINQI_LYRIC_SHOT_DIR"]
            ?? ProcessInfo.processInfo.environment["YINQI_LYRIC_SHOT_DIR"]
        let phasePrefix = ProcessInfo.processInfo.environment["TEST_RUNNER_YINQI_LYRIC_PREFIX"]
            ?? ProcessInfo.processInfo.environment["YINQI_LYRIC_PREFIX"]
            ?? "after"

        let tmpDir = FileManager.default.temporaryDirectory.appendingPathComponent("yinqi-lyric-phase-\(UUID().uuidString)")
        try FileManager.default.createDirectory(at: tmpDir, withIntermediateDirectories: true)
        defer { try? FileManager.default.removeItem(at: tmpDir) }

        func artURL(realName: String, fallbackTop: UIColor, fallbackBottom: UIColor) throws -> URL {
            if let realArtDir {
                let candidate = URL(fileURLWithPath: realArtDir).appendingPathComponent(realName)
                if FileManager.default.fileExists(atPath: candidate.path) {
                    return candidate
                }
            }
            let size = CGSize(width: 472, height: 1024)
            let img = UIGraphicsImageRenderer(size: size).image { ctx in
                let colors = [fallbackTop.cgColor, fallbackBottom.cgColor] as CFArray
                if let grad = CGGradient(colorsSpace: CGColorSpaceCreateDeviceRGB(), colors: colors, locations: [0, 1]) {
                    ctx.cgContext.drawLinearGradient(grad, start: .zero, end: CGPoint(x: 0, y: size.height), options: [])
                }
            }
            let out = tmpDir.appendingPathComponent(realName)
            try XCTUnwrap(img.pngData()).write(to: out)
            return out
        }

        let darkArtURL = try artURL(
            realName: "portrait_scene_02_night_lofi.png",
            fallbackTop: UIColor(red: 0.10, green: 0.13, blue: 0.22, alpha: 1),
            fallbackBottom: UIColor(red: 0.56, green: 0.36, blue: 0.24, alpha: 1)
        )
        let duskArtURL = try artURL(
            realName: "portrait_scene_01_dusk_rooftop.png",
            fallbackTop: UIColor(red: 0.16, green: 0.18, blue: 0.28, alpha: 1),
            fallbackBottom: UIColor(red: 0.72, green: 0.45, blue: 0.26, alpha: 1)
        )
        let brightArtURL = try artURL(
            realName: "portrait_scene_04_bright_greenhouse.png",
            fallbackTop: UIColor(red: 0.94, green: 0.93, blue: 0.88, alpha: 1),
            fallbackBottom: UIColor(red: 0.74, green: 0.85, blue: 0.92, alpha: 1)
        )

        let story = SongArtStory(
            id: 8201,
            songId: song.id,
            title: song.title,
            artist: song.artist,
            orientation: "portrait",
            narrativeMode: .film,
            narrativeLabel: "短篇电影",
            styleKey: "film",
            storyTitle: "花鳥風月 · 实图故事",
            logline: "暗夜到晴窗温室的三幕实景插画故事",
            sceneCount: 3,
            durationMs: 306_000,
            anchorImageId: 9201,
            status: .ready,
            readyCount: 3,
            scenes: [
                SongArtStoryScene(id: 1, sceneNo: 1, summary: "第一幕 · 深夜唱片房微光", imageId: 9201, url: darkArtURL.absoluteString, thumbUrl: darkArtURL.absoluteString, status: .ready),
                SongArtStoryScene(id: 2, sceneNo: 2, summary: "第二幕 · 黄昏天台逆光音箱", imageId: 9202, url: duskArtURL.absoluteString, thumbUrl: duskArtURL.absoluteString, status: .ready),
                SongArtStoryScene(id: 3, sceneNo: 3, summary: "第三幕 · 晴日玻璃温室", imageId: 9203, url: brightArtURL.absoluteString, thumbUrl: brightArtURL.absoluteString, status: .ready)
            ]
        )

        store.demoStoriesBySong[song.id] = [story]
        store.applySongArtStories([story], forSongID: song.id, orientation: .portrait)
        XCTAssertNil(store.activeStory(forLandscape: false), "Story must not auto-enter on load")
        store.selectActiveStory(story.id, forSong: song.id)
        store.preferredPlayerMode = .art
        store.preferredArtLyricStyle = .caption
        store.showLyricTranslation = true
        store.player.seek(to: 74.0) // 「同じ空を見上げている」

        let phoneSize = CGSize(width: 393, height: 852)
        let host = UIHostingController(rootView: NowPlayingView(store: store, onDismiss: {}))
        host.overrideUserInterfaceStyle = .dark
        let window: UIWindow
        if let scene = UIApplication.shared.connectedScenes.compactMap({ $0 as? UIWindowScene }).first {
            window = UIWindow(windowScene: scene)
            window.frame = CGRect(origin: .zero, size: phoneSize)
        } else {
            window = UIWindow(frame: CGRect(origin: .zero, size: phoneSize))
        }
        window.overrideUserInterfaceStyle = .dark
        window.windowLevel = .alert + 1
        window.rootViewController = host
        window.makeKeyAndVisible()
        host.view.frame = window.bounds
        host.view.setNeedsLayout()
        host.view.layoutIfNeeded()
        defer { window.isHidden = true }

        func snap(_ name: String) throws {
            let img = UIGraphicsImageRenderer(size: phoneSize).image { _ in
                window.drawHierarchy(in: window.bounds, afterScreenUpdates: true)
            }
            XCTAssertGreaterThan(img.size.width, 350)
            if let shotDir {
                let outURL = URL(fileURLWithPath: shotDir).appendingPathComponent(name)
                try XCTUnwrap(img.pngData()).write(to: outURL)
            }
        }

        // Capture at +180ms right after mount to test initial-frame Line-0 flash / overlap
        try await Task.sleep(for: .milliseconds(180))
        try snap("\(phasePrefix)-0-open-180ms.png")

        // Wait until scene 1 artwork & 74.0s lyric settle cleanly
        try await Task.sleep(for: .milliseconds(450))
        try snap("\(phasePrefix)-1-pre-74s.png")

        // Trigger lyric transition from 74.0s -> 80.0s (「同じ空を見上げている」 -> 「花鳥風月 移りゆく季節の中で」)
        withAnimation(.easeInOut(duration: 0.26)) {
            store.player.seek(to: 80.0)
        }
        // Capture right inside mid-transition (~120ms)
        try await Task.sleep(for: .milliseconds(120))
        try snap("\(phasePrefix)-2-mid-80s.png")

        // Capture after transition fully settles (~520ms)
        try await Task.sleep(for: .milliseconds(480))
        try snap("\(phasePrefix)-3-settled-80s.png")

        // Verify scene switching state machine keeps playback continuous and tracks manual scene pin
        let uiState = NowPlayingUIState()
        uiState.swipeStoryScene(delta: 1, in: story, currentScene: story.sortedScenes.first, store: store)
        XCTAssertEqual(uiState.manualPinSceneNo, 2, "Swiping forward from scene 1 must pin scene 2")
        uiState.swipeStoryScene(delta: 1, in: story, currentScene: story.sortedScenes[1], store: store)
        XCTAssertEqual(uiState.manualPinSceneNo, 3, "Swiping forward from scene 2 must pin scene 3")
        XCTAssertEqual(store.player.position, 80.0, accuracy: 0.05, "Scene switch must NOT jump playback position")

        // Also capture bright greenhouse scene (scene 3) to inspect light-backdrop lyric & chrome contrast
        let brightOnlyStory = SongArtStory(
            id: 8202,
            songId: song.id,
            title: song.title,
            artist: song.artist,
            orientation: "portrait",
            narrativeMode: .film,
            narrativeLabel: "短篇电影",
            styleKey: "film",
            storyTitle: "晴窗温室 · 亮图对照",
            sceneCount: 3,
            durationMs: 306_000,
            anchorImageId: 9203,
            status: .ready,
            readyCount: 3,
            scenes: [
                SongArtStoryScene(id: 31, sceneNo: 1, summary: "晴日玻璃温室", imageId: 9203, url: brightArtURL.absoluteString, thumbUrl: brightArtURL.absoluteString, status: .ready),
                SongArtStoryScene(id: 32, sceneNo: 2, summary: "黄昏天台", imageId: 9202, url: duskArtURL.absoluteString, thumbUrl: duskArtURL.absoluteString, status: .ready),
                SongArtStoryScene(id: 33, sceneNo: 3, summary: "深夜唱片房", imageId: 9201, url: darkArtURL.absoluteString, thumbUrl: darkArtURL.absoluteString, status: .ready)
            ]
        )
        store.demoStoriesBySong[song.id] = [story, brightOnlyStory]
        store.applySongArtStories([story, brightOnlyStory], forSongID: song.id, orientation: .portrait)
        store.selectActiveStory(brightOnlyStory.id, forSong: song.id)
        try await Task.sleep(for: .milliseconds(600))
        try snap("\(phasePrefix)-4-bright-story.png")

        // Exit story mode and verify clean return without playback jump
        let posBeforeExit = store.player.position
        store.selectActiveStory(nil, forSong: song.id)
        try await Task.sleep(for: .milliseconds(300))
        XCTAssertNil(store.activeStory(forLandscape: false))
        XCTAssertEqual(store.player.position, posBeforeExit, accuracy: 0.05)
        try snap("\(phasePrefix)-5-exited-single-art.png")
    }
    #endif
}
