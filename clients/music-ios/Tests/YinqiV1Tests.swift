import AuthenticationServices
import CoreGraphics
import Foundation
import XCTest
@testable import Yinqi

final class YinqiV1Tests: XCTestCase {

    func testPlaylistAddRequiresServerConfirmationAndAllowsAlreadyPresentSong() throws {
        func editResponse(_ json: String) throws -> PlaylistEditResponse {
            try JSONDecoder().decode(PlaylistEditResponse.self, from: Data(json.utf8))
        }
        XCTAssertTrue(try editResponse(#"{"ok":true,"added":1}"#).confirmsAddition)
        XCTAssertTrue(try editResponse(#"{"ok":true,"added":0}"#).confirmsAddition)
        XCTAssertFalse(try editResponse(#"{"ok":false,"added":0}"#).confirmsAddition)
        XCTAssertFalse(try editResponse(#"{"ok":true}"#).confirmsAddition)
        XCTAssertFalse(try editResponse(#"{"added":1}"#).confirmsAddition)
    }

    func testReloginCancellationAndFailureCannotReportSuccess() {
        let cancellation = NSError(domain: ASAuthorizationError.errorDomain, code: ASAuthorizationError.canceled.rawValue)
        let cancelled = LoginResult(stage: .passkey, error: cancellation)
        guard case .cancelled = cancelled else { return XCTFail("Expected cancellation") }
        XCTAssertFalse(cancelled.didSignIn)

        let failure = LoginResult(stage: .verify, error: MusicHTTPError.status(403))
        guard case .failed(let reason) = failure else { return XCTFail("Expected failure") }
        XCTAssertEqual(reason.message, "通行密钥验证失败，请重试")
        XCTAssertFalse(failure.didSignIn)
        let offline = LoginResult(stage: .verify, error: URLError(.notConnectedToInternet))
        guard case .failed(let connection) = offline else { return XCTFail("Expected connection failure") }
        XCTAssertEqual(connection.message, "连接失败，请重试")
        XCTAssertFalse(offline.didSignIn)
        XCTAssertTrue(LoginResult.signedIn.didSignIn)
    }

    // MARK: - GRDB Catalog & FTS5 Instant Search

    func testCatalogSyncAndFTS5OfflineSearch() throws {
        let db = try LibraryDatabase()
        let songs = [
            Song(id: "s1", title: "花鳥風月", artist: "SEKAI NO OWARI", album: "ENTERTAINMENT", duration: 306, suffix: "flac", bitRate: 980, coverArt: "al-a1", artistId: "ar1", albumId: "a1", track: 1, year: 2012, starred: true, size: 30_000_000, playCount: 15, trackGain: -6.5, trackPeak: 0.99),
            Song(id: "s2", title: "ギターと孤独と蒼い惑星", artist: "結束バンド", album: "結束バンド", duration: 229, suffix: "flac", bitRate: 1000, coverArt: "al-a2", artistId: "ar2", albumId: "a2", track: 5, year: 2022, starred: false, size: 28_000_000, playCount: 40)
        ]
        let albums = [
            Album(id: "a1", name: "ENTERTAINMENT", artist: "SEKAI NO OWARI", artistId: "ar1", year: 2012, songCount: 1, duration: 306, coverArt: "al-a1", starred: true, playCount: 15, played: "2026-12-01", created: "2026-11-01"),
            Album(id: "a2", name: "結束バンド", artist: "結束バンド", artistId: "ar2", year: 2022, songCount: 1, duration: 229, coverArt: "al-a2", starred: false, playCount: 40, played: "2026-12-01", created: "2026-11-02")
        ]
        let artists = [
            Artist(id: "ar1", name: "SEKAI NO OWARI", albumCount: 1, coverArt: "ar-ar1", starred: true),
            Artist(id: "ar2", name: "結束バンド", albumCount: 1, coverArt: "ar-ar2", starred: false)
        ]
        let playlists = [
            Playlist(id: "p1", name: "深夜散步", songCount: 2, duration: 535, coverArt: "pl-p1", comment: "", songIds: ["s1", "s2"])
        ]
        try db.replaceCatalog(CatalogSnapshot(version: "v1", songs: songs, albums: albums, artists: artists, playlists: playlists))

        XCTAssertEqual(db.songCount(), 2)
        XCTAssertEqual(db.meta("catalog_etag"), "v1")
        XCTAssertEqual(db.favoriteSongs().map(\.id), ["s1"])
        XCTAssertEqual(db.songsInPlaylist("p1").map(\.id), ["s1", "s2"])
        XCTAssertEqual(db.song(id: "s1")?.trackGain, -6.5)

        let hit1 = db.searchLocal(query: "花鳥")
        XCTAssertEqual(hit1.songs.map(\.id), ["s1"])
        let hit2 = db.searchLocal(query: "結束")
        XCTAssertEqual(hit2.songs.map(\.id), ["s2"])
        XCTAssertEqual(hit2.artists.map(\.id), ["ar2"])
    }

    #if os(iOS)
    func testSearchDistinguishesPendingFailureAndCompletedEmpty() throws {
        func state(_ json: String) throws -> OnlineSearchState {
            let bucket = try JSONDecoder().decode(OnlineSearchBucket.self, from: Data(json.utf8))
            return OnlineSearchState.resolve(bucket)
        }
        let pending = try state(#"{"available":true,"pending":["netease"],"tracks":[]}"#)
        XCTAssertEqual(pending, .loading)
        XCTAssertFalse(pending.showsNoResults(scope: .all, hasLocal: false, hasOnline: false))
        XCTAssertFalse(OnlineSearchState.failed.showsNoResults(scope: .all, hasLocal: false, hasOnline: false))
        XCTAssertTrue(OnlineSearchState.failed.showsNoResults(scope: .local, hasLocal: false, hasOnline: false))
        XCTAssertEqual(try state(#"{"available":false,"tracks":[]}"#), .failed)
        XCTAssertEqual(try state(#"{"available":true,"tracks":[],"warnings":["gateway timeout"]}"#), .failed)
        let complete = try state(#"{"available":true,"tracks":[],"warnings":[]}"#)
        XCTAssertTrue(complete.showsNoResults(scope: .all, hasLocal: false, hasOnline: false))
        XCTAssertFalse(complete.showsNoResults(scope: .all, hasLocal: true, hasOnline: false))
        XCTAssertTrue(complete.showsNoResults(scope: .online, hasLocal: true, hasOnline: false))
    }

    func testReplayShowsEmptyOnlyAfterSuccessfulSync() {
        XCTAssertEqual(ReplayContentState.resolve(hasContent: false, synchronized: nil), .loading)
        XCTAssertEqual(ReplayContentState.resolve(hasContent: false, synchronized: true), .empty)
        XCTAssertEqual(ReplayContentState.resolve(hasContent: false, synchronized: false), .unavailable)
        XCTAssertEqual(ReplayContentState.resolve(hasContent: true, synchronized: false), .content)
    }

    func testLosslessBadgeRequiresNonemptyAlbumOfKnownLosslessTracks() {
        func song(format: String?) -> Song {
            Song(id: format ?? "unknown", title: "Song", artist: "A", album: "B", duration: nil, suffix: format)
        }
        let album = CollectionPage.Kind.album(id: "a1")
        XCTAssertFalse(CollectionPage.showsLosslessBadge(for: album, songs: []))
        XCTAssertTrue(CollectionPage.showsLosslessBadge(for: album, songs: [song(format: "FLAC"), song(format: "alac")]))
        XCTAssertFalse(CollectionPage.showsLosslessBadge(for: album, songs: [song(format: "flac"), song(format: "mp3")]))
        XCTAssertFalse(CollectionPage.showsLosslessBadge(for: album, songs: [song(format: "flac"), song(format: nil)]))
        XCTAssertFalse(CollectionPage.showsLosslessBadge(for: album, songs: [song(format: "m4a")]))
        XCTAssertFalse(CollectionPage.showsLosslessBadge(for: .playlist(id: "p1"), songs: [song(format: "flac")]))
    }
    #endif

    // MARK: - AudioCacheManager: Dual Tier, Wi-Fi Upgrade & LRU Protection

    @MainActor
    func testAudioCacheWifiUpgradeRemovesSaverAndRespectsPinnedVsAutoLRU() throws {
        let db = try LibraryDatabase()
        let dir = FileManager.default.temporaryDirectory.appending(component: "yinqi-cache-\(UUID())")
        defer { try? FileManager.default.removeItem(at: dir) }

        let manager = AudioCacheManager(
            db: db, directory: dir,
            resolveTarget: { _, _ in throw MusicHTTPError.noSession },
            fetchFile: { _ in throw MusicHTTPError.noSession }
        )

        let song = Song(id: "s1", title: "Test", artist: "A", album: "B", duration: 200, suffix: "flac", bitRate: 900, coverArt: nil, size: 1024)

        // 1. Commit cellular saver file first
        let tmpSaver = FileManager.default.temporaryDirectory.appending(component: UUID().uuidString)
        try Data(repeating: 1, count: 512).write(to: tmpSaver)
        try manager.commitDownloadedFile(from: tmpSaver, song: song, variant: .saver, tier: .auto)

        // Cellular & offline hit saver; Wi-Fi returns nil to trigger upgrade
        XCTAssertEqual(manager.localTarget(for: song, network: .cellular)?.variant, .saver)
        XCTAssertEqual(manager.localTarget(for: song, network: .offline)?.variant, .saver)
        XCTAssertNil(manager.localTarget(for: song, network: .wifi))

        // 2. Commit full-quality original on Wi-Fi -> saver copy must be pruned atomically
        let tmpOrig = FileManager.default.temporaryDirectory.appending(component: UUID().uuidString)
        try Data(repeating: 2, count: 1024).write(to: tmpOrig)
        try manager.commitDownloadedFile(from: tmpOrig, song: song, variant: .original, tier: .pinned)

        XCTAssertEqual(db.audioCacheRecords(songID: "s1").map(\.variant), [.original])
        XCTAssertEqual(manager.localTarget(for: song, network: .wifi)?.variant, .original)
        // Cellular also prefers already-cached original (zero data!)
        XCTAssertEqual(manager.localTarget(for: song, network: .cellular)?.variant, .original)
        XCTAssertTrue(manager.isPinned("s1"))

        // 3. Clear auto cache never deletes pinned songs
        let song2 = Song(id: "s2", title: "Auto", artist: "A", album: "B", duration: 180, suffix: "mp3", bitRate: 320, coverArt: nil, size: 256)
        let tmpAuto = FileManager.default.temporaryDirectory.appending(component: UUID().uuidString)
        try Data(repeating: 3, count: 256).write(to: tmpAuto)
        try manager.commitDownloadedFile(from: tmpAuto, song: song2, variant: .original, tier: .auto)
        try db.replaceCatalog(CatalogSnapshot(version: "v1", songs: [song, song2], albums: [], artists: [], playlists: []))
        XCTAssertEqual(manager.summary.totalCount, 2)
        XCTAssertEqual(manager.pinnedSongIDs.count, 1)
        XCTAssertEqual(db.downloadedSongs().map(\.id), [song.id])

        manager.clearAutoCache()
        XCTAssertTrue(manager.isPinned("s1"))
        XCTAssertFalse(manager.isCached("s2"))
        XCTAssertEqual(manager.summary.pinnedCount, 1)
        XCTAssertEqual(manager.summary.autoCount, 0)
    }

    // MARK: - LyricModel: Credits, Pure Music, Ruby & Stagger

    func testLyricModelFiltersCreditsPureMusicAndRuby() {
        let pure = LyricsDocument(synced: true, lines: [
            LyricLinePayload(t: 0, text: "纯音乐，请欣赏", sub: nil, d: nil, duet: nil)
        ], from: nil, cid: nil, hidden: false, offsetMS: 0, note: nil)
        XCTAssertTrue(LyricModel.buildItems(from: pure).isEmpty)

        let doc = LyricsDocument(synced: true, lines: [
            LyricLinePayload(t: 500, text: "作词：250", sub: nil, d: 2000, duet: nil),
            LyricLinePayload(t: 1500, text: "Producer: 250", sub: nil, d: 2000, duet: nil),
            LyricLinePayload(t: 5000, text: "言(い)い聞(き)かせた言葉(ことば)", sub: "反复叮嘱的话语", d: 4000, duet: nil),
            LyricLinePayload(t: 18000, text: "夜空を見上げて", sub: nil, d: 4000, duet: nil)
        ], from: "test", cid: "c1", hidden: false, offsetMS: 0, note: nil)

        let items = LyricModel.buildItems(from: doc)
        let creditLines = items.filter(\.isCredit)
        XCTAssertEqual(creditLines.count, 2)
        // Credit line is skipped as active focal line
        XCTAssertNil(LyricModel.activeIndex(in: items, atSeconds: 1.0, offsetSeconds: 0))
        // Inline ruby stripped cleanly (>=3 matches)
        let firstSung = items.first { $0.isPlayableLine }
        if case .line(let text, let sub, _, _, _) = firstSung?.kind {
            XCTAssertEqual(text, "言い聞かせた言葉")
            XCTAssertEqual(sub, "反复叮嘱的话语")
        } else {
            XCTFail("Expected playable lyric line")
        }
        // Interlude inserted between 9000ms end and 18000ms next (>=8000ms gap)
        XCTAssertTrue(items.contains { if case .interlude = $0.kind { return true }; return false })
        // Stagger is 0 for the focal and past lines and grows for upcoming visible lines
        let delays = LyricModel.computeStaggerDelays(rowCount: 6, focalIndex: 2)
        XCTAssertEqual(Array(delays.prefix(3)), [0, 0, 0])
        XCTAssertGreaterThan(delays[3], 0)
        XCTAssertGreaterThan(delays[5], delays[3])
    }

    func testResilientLyricsWordTimingAndOnlineServiceModelsDecode() throws {
        // Real PetitLyrics/LDDC payload shape returned by Hakoniwa /api/music/lyrics/{id}
        let lyricsJSON = """
        {
          "synced": true,
          "from": "petitlyrics",
          "cid": "abc123",
          "offset_ms": -1460,
          "offset_source": "auto",
          "offset_confidence": 0.893,
          "checking": true,
          "note": "",
          "lines": [
            {
              "t": 2228,
              "d": 6171,
              "text": "君がいた夏は",
              "sub": "有你在的夏天",
              "w": [[0, 614, "君"], [614, 550, "が"], [1164, 417, "い"], [1581, 517, "た"], [2098, 1067, "夏"], [3165, 419, "は"]]
            }
          ]
        }
        """.data(using: .utf8)!
        let doc = try JSONDecoder().decode(LyricsDocument.self, from: lyricsJSON)
        XCTAssertTrue(doc.synced)
        XCTAssertTrue(doc.isChecking)
        XCTAssertEqual(doc.offsetMS, -1460)
        let items = LyricModel.buildItems(from: doc)
        let sung = items.first { $0.isPlayableLine }
        if case .line(let text, let sub, _, _, let words) = sung?.kind {
            XCTAssertEqual(text, "君がいた夏は")
            XCTAssertEqual(sub, "有你在的夏天")
            XCTAssertEqual(words.count, 6)
            XCTAssertEqual(words.first?.text, "君")
        } else {
            XCTFail("Expected word-timed lyric line")
        }

        // Real /api/music/song-art/{id}/images payload shape
        let artJSON = """
        {"ok": true, "cover_image_id": 42, "images": [{"image_id": 42, "url": "/api/atelier/images/42/image", "style_label": "胶片水彩"}]}
        """.data(using: .utf8)!
        let artRes = try JSONDecoder().decode(SongArtImagesResponse.self, from: artJSON)
        XCTAssertEqual(artRes.coverImageId, 42)
        XCTAssertEqual(artRes.images.first?.styleLabel, "胶片水彩")

        // Real /api/music/song-art/images/{id}/repair payload shape & quick repair presets
        let repairJSON = """
        {"ok": true, "mode": "wait", "song_id": "s1", "variant": "song-preset.film", "repair_of": 42, "orientation": "portrait"}
        """.data(using: .utf8)!
        let repairRes = try JSONDecoder().decode(SongArtRepairResponse.self, from: repairJSON)
        XCTAssertEqual(repairRes.ok, true)
        XCTAssertEqual(repairRes.repairOf, 42)
        XCTAssertEqual(repairRes.orientation, "portrait")
        #if os(iOS)
        XCTAssertEqual(SongArtRepairChip.presets.count, 5)
        XCTAssertTrue(SongArtRepairChip.presets.allSatisfy { !$0.label.isEmpty && !$0.prompt.isEmpty })
        #endif
    }

    // MARK: - Router & Unified SongMenuSpec

    @MainActor
    func testRouterPerTabStacksDoubleTapAndReturnToPlayer() {
        let router = AppRouter()
        var returned = false
        router.onReturnToPlayer = { returned = true }

        router.push(.album(id: "al1"))
        router.selectTab(.library)
        router.push(.favorites)
        XCTAssertEqual(router.listenPath, [.album(id: "al1")])
        XCTAssertEqual(router.libraryPath, [.favorites])

        // Double tap library pops to root, second double tap increments scrollToTopToken
        router.selectTab(.library)
        XCTAssertTrue(router.libraryPath.isEmpty)
        let before = router.scrollToTopToken
        router.selectTab(.library)
        XCTAssertEqual(router.scrollToTopToken, before + 1)

        // Open from player -> pop triggers returnToPlayer
        router.openFromPlayer(.artist(id: "ar1"))
        router.setPath([], for: .library)
        XCTAssertTrue(returned)
    }

    #if os(iOS)
    func testSongMenuSpecFixedOrderAndContextualHiding() {
        let song = Song(id: "s1", title: "T", artist: "A", album: "Al", artistId: "ar1", albumId: "al1")

        let normal = SongMenuSpec.groups(for: song, context: SongMenuContext())
        XCTAssertEqual(normal.map(\.title), ["播放", "收藏", "听感", "前往", "离线", "资料"])
        XCTAssertEqual(normal[0].actions, [.playNext, .appendQueue])
        XCTAssertEqual(normal[1].actions, [.toggleFavorite, .addToPlaylist])
        XCTAssertEqual(normal[2].actions, [.momentMore, .momentCool])
        XCTAssertEqual(normal[3].actions, [.goToAlbum("al1"), .goToArtist("ar1")])
        XCTAssertEqual(normal[4].actions, [.downloadOffline])

        let inPlayerInAlbum = SongMenuSpec.groups(
            for: song,
            context: SongMenuContext(isCurrentPlaying: true, hideFavoriteButton: true, currentAlbumID: "al1", isPinnedOffline: true, showAvoid: true)
        )
        XCTAssertEqual(inPlayerInAlbum.map(\.title), ["收藏", "听感", "前往", "离线", "资料"])
        XCTAssertEqual(inPlayerInAlbum[0].actions, [.addToPlaylist])
        XCTAssertEqual(inPlayerInAlbum[1].actions, [.momentMore, .momentCool])
        XCTAssertEqual(inPlayerInAlbum[2].actions, [.goToArtist("ar1")])
        XCTAssertEqual(inPlayerInAlbum[3].actions, [.removeOffline])
        XCTAssertEqual(inPlayerInAlbum[4].actions, [.playSimilar, .avoidSong, .songInfo])

        let onlineSong = Song(id: "online:netease:123", title: "O", artist: "Artist", album: "Al")
        let onlineGroups = SongMenuSpec.groups(for: onlineSong, context: SongMenuContext())
        XCTAssertTrue(onlineGroups.contains { $0.title == "入库" && $0.actions == [.ingestOnline] })
    }
    #endif

    // MARK: - AudioTrackIntelligence & Home Module Preferences

    func testAudioTrackIntelligenceGainAndBeatPulse() throws {
        let intel = AudioTrackIntelligence(
            songID: "s1",
            integratedLUFS: -8.0,
            peakDB: -0.5,
            bpm: 120.0,
            beatSeconds: [0.5, 1.0, 1.5, 2.0],
            outroStartSeconds: 210.0
        )
        // -14 LUFS target vs -8 LUFS measured => -6 dB attenuation (~0.5 linear)
        let gain = try XCTUnwrap(intel.normalizationGain)
        XCTAssertEqual(gain, Float(pow(10.0, -6.0 / 20.0)), accuracy: 0.01)
        // Exact beat hit => pulse close to 1.0; midway between beats => low pulse
        XCTAssertGreaterThan(intel.beatPulse(at: 1.0), 0.95)
        XCTAssertLessThan(intel.beatPulse(at: 1.25), 0.20)
    }

    func testSavedHomeModulesDropRemovedKindsAndKeepOrder() throws {
        let legacy = #"[{"kind":"albums","enabled":true},{"kind":"netease_playlists","enabled":true},{"kind":"ai_tune","enabled":false},{"kind":"editorial","enabled":false}]"#
        let prefs = try XCTUnwrap(HomeModuleKind.decodeSaved(Data(legacy.utf8)))
        XCTAssertEqual(prefs.map(\.kind), [.albums, .editorial])
        XCTAssertEqual(prefs.last?.enabled, false)
    }

    #if os(iOS)
    func testYouTubeLinkDetection() {
        XCTAssertTrue(YouTubeLinkIngestRow.isYouTubeLink("https://www.youtube.com/watch?v=abc"))
        XCTAssertTrue(YouTubeLinkIngestRow.isYouTubeLink("  https://youtu.be/abc "))
        XCTAssertFalse(YouTubeLinkIngestRow.isYouTubeLink("youtube"))
        XCTAssertFalse(YouTubeLinkIngestRow.isYouTubeLink("米津玄師"))
    }
    #endif

    func testHomeModuleDefaultsCoverAllKinds() {
        let defaults = HomeModuleKind.defaultPrefs
        XCTAssertEqual(defaults.count, HomeModuleKind.allCases.count)
        XCTAssertEqual(Set(defaults.map(\.kind)), Set(HomeModuleKind.allCases))
        XCTAssertEqual(defaults.first(where: { $0.kind == .editorial })?.enabled, true)
        XCTAssertEqual(defaults.first(where: { $0.kind == .neteaseDaily })?.enabled, true)
    }

    // MARK: - Dynamic Island & Lock Screen Live Activity Snapshot

    func testLiveActivityLyricSnapshotAndTimerRange() throws {
        let doc = LyricsDocument(synced: true, lines: [
            LyricLinePayload(t: 5000, text: "花鳥風月 移りゆく季節の中で", sub: "花鸟风月 在流转的四季之中", d: 5000, duet: nil),
            LyricLinePayload(t: 20000, text: "変わらない光を胸に抱きしめて", sub: "将永恒不变的光芒紧拥在怀里", d: 5000, duet: nil)
        ], from: "test", cid: "c1", hidden: false, offsetMS: 0, note: nil)
        let items = LyricModel.buildItems(from: doc)

        let duringFirst = LiveActivityLyricSnapshot.resolve(items: items, atSeconds: 7.0, offsetSeconds: 0, showTranslation: true)
        XCTAssertEqual(duringFirst.lyricText, "花鳥風月 移りゆく季節の中で")
        XCTAssertEqual(duringFirst.lyricSub, "花鸟风月 在流转的四季之中")
        XCTAssertEqual(duringFirst.nextLyricText, "変わらない光を胸に抱きしめて")

        let noSub = LiveActivityLyricSnapshot.resolve(items: items, atSeconds: 7.0, offsetSeconds: 0, showTranslation: false)
        XCTAssertNil(noSub.lyricSub)

        let duringInterlude = LiveActivityLyricSnapshot.resolve(items: items, atSeconds: 14.0, offsetSeconds: 0, showTranslation: true)
        XCTAssertEqual(duringInterlude.lyricText, "♪ 间奏")
        XCTAssertEqual(duringInterlude.nextLyricText, "変わらない光を胸に抱きしめて")

        #if os(iOS)
        let now = Date()
        let playingState = YinqiLiveActivityAttributes.ContentState(
            songID: "s1", songTitle: "花鳥風月", artist: "SEKAI NO OWARI",
            lyricText: duringFirst.lyricText, lyricSub: duringFirst.lyricSub, nextLyricText: duringFirst.nextLyricText,
            isPlaying: true, isFavorite: true, durationSeconds: 200, positionSeconds: 50,
            updatedAt: now, coverVersion: 1,
            primaryColor: .fallbackPrimary, secondaryColor: .fallbackSecondary, accentColor: .fallbackAccent
        )
        let range = try XCTUnwrap(playingState.liveTimerRange)
        XCTAssertEqual(range.upperBound.timeIntervalSince(range.lowerBound), 200, accuracy: 0.01)
        XCTAssertEqual(playingState.compactLyricDisplay, "花鳥風月 移りゆく季節の中で")
        #endif
    }

    // MARK: - Scrobble Outbox Persistence

    func testScrobbleOutboxPersistsAndDrains() throws {
        let db = try LibraryDatabase()
        let song = Song(id: "s1", title: "初言", artist: "花譜", album: "観測", duration: 222)
        let item = ScrobbleOutboxItem(
            id: UUID().uuidString.lowercased(), song: song, duration: 222, listened: 210,
            position: 220, reason: "ended", resumed: false, startedMS: 1_700_000_000_000, shouldScrobbleLibrary: true
        )
        db.enqueueScrobble(item)
        XCTAssertEqual(db.pendingScrobbles().count, 1)
        XCTAssertEqual(db.pendingScrobbles().first?.id, item.id)
        db.removeScrobble(id: item.id)
        XCTAssertTrue(db.pendingScrobbles().isEmpty)
    }

    // MARK: - Orientation Isolation, 9:16 Preset & Native Now Playing Default

    @MainActor
    func testSongArtOrientationIsolationDualCoversAndNativeNowPlayingDefault() throws {
        let db = try LibraryDatabase()
        let store = YinqiStore(database: db, enableNetworkMonitor: false)
        // Live Activity defaults OFF so iOS native System Now Playing never fights with a second card
        XCTAssertFalse(store.liveActivityEnabled)
        XCTAssertEqual(SongArtAspectPreset.mobileFull.sizeParam, "852x1846")
        XCTAssertTrue(SongArtAspectPreset.mobileFull.isPortrait)
        XCTAssertFalse(SongArtAspectPreset.desktop3x2.isPortrait)

        let land1 = SongArtImage(imageId: 101, url: "/api/atelier/images/101/image", width: 1536, height: 1024, orientation: "landscape")
        let land2 = SongArtImage(imageId: 102, url: "/api/atelier/images/102/image", width: 1536, height: 1024, orientation: "landscape")
        let port1 = SongArtImage(imageId: 201, url: "/api/atelier/images/201/image", width: 941, height: 1672, orientation: "portrait")
        let port2 = SongArtImage(imageId: 202, url: "/api/atelier/images/202/image", width: 1024, height: 1536, orientation: "portrait")

        store.applySongArtResponse(SongArtImagesResponse(
            images: [land1, port1, land2, port2],
            coverImageId: 102,
            landscapeCoverImageId: 102,
            portraitCoverImageId: 202,
            activeJobs: 0
        ))

        // Portrait strictly isolates portrait images with portrait cover pinned first
        XCTAssertEqual(store.songArtImages(forLandscape: false).map(\.imageId), [202, 201])
        XCTAssertEqual(store.songArtCoverID(forLandscape: false), 202)
        // Landscape strictly isolates landscape images with landscape cover pinned first
        XCTAssertEqual(store.songArtImages(forLandscape: true).map(\.imageId), [102, 101])
        XCTAssertEqual(store.songArtCoverID(forLandscape: true), 102)

        // Pinning portrait art never alters landscape cover ID
        store.pinSongArt(songID: "s1", imageID: 201, isPortrait: true)
        XCTAssertEqual(store.songArtCoverID(forLandscape: false), 201)
        XCTAssertEqual(store.songArtCoverID(forLandscape: true), 102)
    }

    @MainActor
    func testAudioCacheRejectsNonAudioAndPurgesEmptyCorruptFiles() throws {
        let db = try LibraryDatabase()
        let dir = FileManager.default.temporaryDirectory.appendingPathComponent("yinqi-cache-bad-\(UUID().uuidString)")
        let cache = AudioCacheManager(
            db: db,
            directory: dir,
            resolveTarget: { _, _ in throw MusicHTTPError.noSession },
            fetchFile: { _ in throw MusicHTTPError.noSession }
        )
        let song = Song(id: "sakura-1", title: "桜の頃", artist: "IDOLM@STER", album: "Single", suffix: "flac", size: 10000)

        // HTML error body must be rejected and never committed to local cache
        let badTemp = dir.appendingPathComponent("bad.tmp")
        try FileManager.default.createDirectory(at: dir, withIntermediateDirectories: true)
        try Data("<html>502 Bad Gateway</html>".utf8).write(to: badTemp)
        XCTAssertThrowsError(try cache.commitDownloadedFile(from: badTemp, song: song, variant: .original, tier: .auto, mimeType: "text/html"))
        XCTAssertFalse(cache.isCached(song.id))

        // Valid audio/mp4 stream saves with real .m4a extension even if song.suffix says flac
        let goodTemp = dir.appendingPathComponent("good.tmp")
        try Data(repeating: 0x11, count: 8192).write(to: goodTemp)
        try cache.commitDownloadedFile(from: goodTemp, song: song, variant: .original, tier: .auto, mimeType: "audio/mp4")
        let local = try XCTUnwrap(cache.localTarget(for: song, network: .wifi))
        XCTAssertEqual(local.url.pathExtension, "m4a")

        // Jumping ahead inside a playlist preserves every song (never shrinks the list)
        let songs = (1...10).map { i in Song(id: "pl-\(i)", title: "Song \(i)", artist: "A", album: "Al") }
        let store = YinqiStore(database: db, enableNetworkMonitor: false)
        store.player.replaceQueue(songs, at: 0)
        store.player.jumpToQueueIndex(7)
        XCTAssertEqual(store.player.queue.songs.count, 10)
        XCTAssertEqual(store.player.queue.index, 7)
        XCTAssertEqual(store.player.queue.songs.first?.id, "pl-1")
    }

    @MainActor
    func testUXReviewRegressionInvariants() throws {
        let db = try LibraryDatabase()
        let store1 = YinqiStore(database: db, enableNetworkMonitor: false)
        store1.preferredPlayerMode = .art
        let store2 = YinqiStore(database: db, enableNetworkMonitor: false)
        XCTAssertEqual(store2.preferredPlayerMode, .art)

        // Magic-byte sniffing: fLaC header -> .flac, OggS -> rejected, JSON -> rejected
        let dir = FileManager.default.temporaryDirectory.appendingPathComponent("yinqi-sniff-\(UUID().uuidString)")
        defer { try? FileManager.default.removeItem(at: dir) }
        try FileManager.default.createDirectory(at: dir, withIntermediateDirectories: true)
        let cache = AudioCacheManager(
            db: db, directory: dir,
            resolveTarget: { _, _ in throw MusicHTTPError.noSession },
            fetchFile: { _ in throw MusicHTTPError.noSession }
        )
        let sFlac = Song(id: "sn-1", title: "F", artist: "A", album: "B", suffix: nil, size: 8192)
        let flacTmp = dir.appendingPathComponent("f.tmp")
        var flacBytes = Data("fLaC".utf8)
        flacBytes.append(Data(repeating: 0x22, count: 8188))
        try flacBytes.write(to: flacTmp)
        try cache.commitDownloadedFile(from: flacTmp, song: sFlac, variant: .original, tier: .auto, mimeType: "application/octet-stream")
        XCTAssertEqual(cache.localTarget(for: sFlac, network: .wifi)?.url.pathExtension, "flac")

        let oggTmp = dir.appendingPathComponent("o.tmp")
        var oggBytes = Data("OggS".utf8)
        oggBytes.append(Data(repeating: 0x33, count: 8188))
        try oggBytes.write(to: oggTmp)
        let sOgg = Song(id: "sn-2", title: "O", artist: "A", album: "B", suffix: "ogg", size: 8192)
        XCTAssertThrowsError(try cache.commitDownloadedFile(from: oggTmp, song: sOgg, variant: .original, tier: .auto, mimeType: "audio/ogg"))

        // Corrupting cached file on disk -> validRecords purges AND refreshes cachedSongIDs immediately
        let cachedURL = try XCTUnwrap(cache.localTarget(for: sFlac, network: .wifi)?.url)
        try Data().write(to: cachedURL) // truncate to 0 bytes
        XCTAssertNil(cache.localTarget(for: sFlac, network: .wifi))
        XCTAssertFalse(cache.isCached(sFlac.id))

        // Shuffled replaceQueue preserves original order & reflects active shuffle state
        let tracks = (1...6).map { i in Song(id: "sh-\(i)", title: "T\(i)", artist: "A", album: "B") }
        store2.player.replaceQueue(tracks, at: 0, shuffled: true)
        XCTAssertTrue(store2.player.shuffleEnabled)
        let activeID = store2.player.current?.id
        store2.player.toggleShuffle()
        XCTAssertFalse(store2.player.shuffleEnabled)
        XCTAssertEqual(store2.player.queue.songs.map(\.id), tracks.map(\.id))
        XCTAssertEqual(store2.player.current?.id, activeID)

        // Deep navigation from player (Artist -> Album -> Back to Artist) must NOT prematurely pop player back open
        let router = AppRouter()
        var returnCount = 0
        router.onReturnToPlayer = { returnCount += 1 }
        router.openFromPlayer(.artist(id: "ar1"))
        router.push(.album(id: "al1"))
        router.setPath([.artist(id: "ar1")], for: .listen)
        XCTAssertEqual(returnCount, 0)
        router.setPath([], for: .listen)
        XCTAssertEqual(returnCount, 1)

    }

    @MainActor
    func testArtLyricStylePersistence() throws {
        let db = try LibraryDatabase()
        db.setMeta("art_lyric_style_v2", value: "vertical")
        let store = YinqiStore(database: db, enableNetworkMonitor: false)
        XCTAssertEqual(store.preferredArtLyricStyle, .caption)
        XCTAssertEqual(ArtLyricStyle.allCases.map(\.shortLabel), ["动态", "竖排", "隐藏"])

        for style in [ArtLyricStyle.caption, .vertical, .pureArt] {
            store.preferredArtLyricStyle = style
            XCTAssertEqual(YinqiStore(database: db, enableNetworkMonitor: false).preferredArtLyricStyle, style)
        }
        // 老版已裁撤的样式持久化值平滑兼容回「动态」
        db.setMeta("art_lyric_style_v3", value: "storybook")
        XCTAssertEqual(YinqiStore(database: db, enableNetworkMonitor: false).preferredArtLyricStyle, .caption)

        db.setMeta("art_lyric_style_v3", value: "unknown")
        XCTAssertEqual(YinqiStore(database: db, enableNetworkMonitor: false).preferredArtLyricStyle, .caption)
    }

    @MainActor
    func testSongArtDefectTagsAndArchiveInDemoMode() async throws {
        let db = try LibraryDatabase()
        let store = YinqiStore(database: db, enableNetworkMonitor: false)
        store.isDemoMode = true
        let img1 = SongArtImage(imageId: 901, url: "/a1.jpg", orientation: "portrait")
        let img2 = SongArtImage(imageId: 902, url: "/a2.jpg", orientation: "portrait")
        store.currentPortraitSongArtImages = [img1, img2]
        store.songArtGallery = [
            SongArtGalleryItem(imageId: 901, songId: "s1", title: "T1", artist: "A", url: "/a1.jpg", orientation: "portrait"),
            SongArtGalleryItem(imageId: 902, songId: "s1", title: "T1", artist: "A", url: "/a2.jpg", orientation: "portrait")
        ]

        // 仅保存畸形标注
        let ok1 = await store.saveSongArtDefects(imageID: 901, defectTags: ["大头/比例", "手/多指"], rating: 2, archive: false, songID: "s1")
        XCTAssertTrue(ok1)
        XCTAssertEqual(store.currentPortraitSongArtImages.first(where: { $0.imageId == 901 })?.defectTags, ["手/多指", "大头/比例"])

        // 标畸形并归档：自动移出当前歌曲活跃曲绘列表，留下下一张好画
        let ok2 = await store.saveSongArtDefects(imageID: 901, defectTags: ["手/多指"], rating: 1, archive: true, songID: "s1")
        XCTAssertTrue(ok2)
        XCTAssertEqual(store.currentPortraitSongArtImages.map(\.imageId), [902])
    }

    #if os(iOS)
    func testArtAutoFadeRequiresActivePlaybackAndAnUnobstructedPainting() {
        func shouldFade(
            artMode: Bool = true, playing: Bool = true, failure: Bool = false,
            hasArt: Bool = true, modal: Bool = false, adjusting: Bool = false, scrubbing: Bool = false
        ) -> Bool {
            ArtAutoFadePolicy.shouldAutoFade(
                isArtMode: artMode, isPlaying: playing, hasFailure: failure, hasOrientationArt: hasArt,
                hasModalOpen: modal, isAdjustingFrame: adjusting, isScrubbing: scrubbing
            )
        }
        XCTAssertEqual(ArtAutoFadePolicy.idleDurationSeconds, 4)
        XCTAssertTrue(shouldFade())
        XCTAssertFalse(shouldFade(artMode: false))
        XCTAssertFalse(shouldFade(playing: false))
        XCTAssertFalse(shouldFade(failure: true))
        XCTAssertFalse(shouldFade(hasArt: false))
        XCTAssertFalse(shouldFade(modal: true))
        XCTAssertFalse(shouldFade(adjusting: true))
        XCTAssertFalse(shouldFade(scrubbing: true))
    }

    func testVerticalPoemRequiresCJKInAtLeastHalfOfPlayableLines() {
        let english = artTestLyric(0, "Hold the light")
        let credit = artTestLyric(1, "作詞：作者", credit: true)
        let gap = LyricDisplayItem(id: 2, startMS: 2_000, endMS: 4_000, kind: .interlude(untilMS: 4_000))
        XCTAssertFalse(ArtVerticalPoem.supports([credit, gap]))
        XCTAssertFalse(ArtVerticalPoem.supports([credit, gap, english]))
        for text in ["「かな」", "ｶﾀｶﾅ", "漢字", "𠮷", "한글", "Night 空"] {
            let cjk = artTestLyric(3, text)
            XCTAssertTrue(ArtVerticalPoem.supports([english, credit, gap, cjk]), text)
            XCTAssertFalse(ArtVerticalPoem.supports([english, credit, gap, cjk, artTestLyric(4, "Never far")]), text)
        }
    }

    func testVerticalPoemAgesThreeVersesAndStartsOverAtDiscontinuities() {
        let gap = LyricDisplayItem(id: 5, startMS: 5_000, endMS: 6_000, kind: .interlude(untilMS: 6_000))
        let items = [
            artTestLyric(0, "一"), artTestLyric(1, "作詞", credit: true),
            artTestLyric(2, "二"), artTestLyric(3, "三"), artTestLyric(4, "四"), gap,
            artTestLyric(6, "五"), artTestLyric(7, "六"), artTestLyric(8, "七")
        ]
        func next(_ previous: [LyricDisplayItem], _ index: Int?) -> [LyricDisplayItem] {
            ArtVerticalPoem.columns(in: items, advancing: previous, to: index)
        }
        let first = next([], 0)
        XCTAssertEqual(first.map(\.id), [0])
        let second = next(first, 2)
        XCTAssertEqual(second.map(\.id), [2, 0])
        let third = next(second, 3)
        XCTAssertEqual(third.map(\.id), [3, 2, 0])
        XCTAssertEqual(ArtVerticalPoem.ageOpacities, [1.0, 0.58, 0.34])
        let fourth = next(third, 4)
        XCTAssertEqual(fourth.map(\.id), [4, 3, 2])
        XCTAssertEqual(next(fourth, 4), fourth)
        XCTAssertEqual(next(fourth, 5), [])
        XCTAssertEqual(next(fourth, 6).map(\.id), [6])
        XCTAssertEqual(next(next(fourth, 5), 6).map(\.id), [6])
        XCTAssertEqual(next(next([], 6), 8).map(\.id), [8])
        XCTAssertEqual(next(fourth, 3).map(\.id), [3])
        XCTAssertEqual(next(fourth, nil), [])
        let nextSong = [artTestLyric(0, "新しい歌")]
        XCTAssertEqual(ArtVerticalPoem.columns(in: nextSong, advancing: [], to: 0), nextSong)
    }
    #endif

    private func artTestLyric(_ id: Int, _ text: String, credit: Bool = false) -> LyricDisplayItem {
        LyricDisplayItem(
            id: id, startMS: Double(id * 1_000), endMS: nil,
            kind: .line(text: text, translation: nil, isCredit: credit, duet: false, words: [])
        )
    }

    @MainActor
    func testSongArtReturnFailureVisibilityDismissDragAndFullBleedCropTransform() throws {
        // 1) SongArtImagesResponse decodes recent_error cleanly; returning after skipping shows visible failure
        //    instead of silently disappearing, and a wrong-orientation landscape image never counts as portrait success.
        let jsonData = Data("""
        {"ok":true,"images":[{"image_id":3685,"url":"/api/atelier/images/3685/image","width":1672,"height":941,"orientation":"landscape"}],"active_jobs":0,"recent_error":"模型连续返回了横竖相反的图，未保存，请重试"}
        """.utf8)
        let decoded = try JSONDecoder().decode(SongArtImagesResponse.self, from: jsonData)
        XCTAssertEqual(decoded.recentError, "模型连续返回了横竖相反的图，未保存，请重试")
        XCTAssertEqual(decoded.activeJobs, 0)

        let db = try LibraryDatabase()
        let store = YinqiStore(database: db, enableNetworkMonitor: false)
        store.currentSongArtSongID = "song-a"
        store.pendingUserSongArtDraws["song-a"] = PendingSongArtDraw(isPortrait: true, baselineImageIDs: [])
        // Simulate returning to song-a after skipping away while it failed
        store.applySongArtResponse(decoded)
        XCTAssertEqual(store.currentPortraitSongArtImages.count, 0)
        XCTAssertEqual(store.currentSongArtRecentError, "模型连续返回了横竖相反的图，未保存，请重试")
        XCTAssertTrue(store.toast?.message.contains("曲绘未画成") == true)
        XCTAssertNil(store.pendingUserSongArtDraws["song-a"])

        // When a real portrait image arrives on return, recentError clears and success toast fires
        store.pendingUserSongArtDraws["song-a"] = PendingSongArtDraw(isPortrait: true, baselineImageIDs: [])
        let okRes = SongArtImagesResponse(
            ok: true,
            images: [SongArtImage(imageId: 3690, url: "/api/atelier/images/3690/image", width: 941, height: 1672, orientation: "portrait")],
            portraitCoverImageId: 3690,
            activeJobs: 0,
            recentError: ""
        )
        store.applySongArtResponse(okRes)
        XCTAssertEqual(store.currentPortraitSongArtImages.count, 1)
        XCTAssertNil(store.currentSongArtRecentError)
        XCTAssertEqual(store.toast?.message, "新曲绘已画好")

        #if os(iOS)
        // 2) Unified `.global` vertical dismiss state machine:
        //    - horizontal swipes (art paging) are locked out as `.ignored`
        //    - slow drag holds exact Y mid-pause with zero oscillation; short release snaps back to 0
        //    - drag past threshold OR quick downward flick commits dismiss cleanly without getting stuck
        var drag = PlayerDismissDragState()
        XCTAssertEqual(drag.update(translation: CGSize(width: -42, height: 8)), 0)
        XCTAssertEqual(drag.axis, .ignored)
        XCTAssertEqual(drag.update(translation: CGSize(width: -42, height: 180)), 0) // stays ignored for this touch
        XCTAssertFalse(drag.finish(predictedEndHeight: 280, containerHeight: 874))
        XCTAssertEqual(drag.offsetY, 0)

        // Slow downward drag paused mid-way (< threshold) -> holds steady, then snaps cleanly back to 0
        XCTAssertEqual(drag.update(translation: CGSize(width: 4, height: 52)), 52)
        XCTAssertEqual(drag.axis, .verticalDismiss)
        XCTAssertEqual(drag.update(translation: CGSize(width: 6, height: 52)), 52) // steady during pause
        XCTAssertFalse(drag.finish(predictedEndHeight: 60, containerHeight: 874))
        XCTAssertEqual(drag.offsetY, 0)
        XCTAssertFalse(drag.isFinishingDismiss)

        // Slow drag past threshold (>= 130) -> commits dismiss
        XCTAssertEqual(drag.update(translation: CGSize(width: 2, height: 145)), 145)
        XCTAssertTrue(drag.finish(predictedEndHeight: 150, containerHeight: 874))
        XCTAssertTrue(drag.isFinishingDismiss)
        drag.reset()
        XCTAssertEqual(drag.offsetY, 0)
        XCTAssertFalse(drag.isFinishingDismiss)

        // Quick downward flick (short distance 48pt, fast predicted velocity 290pt) -> commits dismiss
        XCTAssertEqual(drag.update(translation: CGSize(width: 0, height: 48)), 48)
        XCTAssertTrue(drag.finish(predictedEndHeight: 290, containerHeight: 874))
        #endif

        // 3) ArtCropTransform: guaranteed proportional aspect-fill with zero side bars even on narrow/tall/wide images,
        //    clamped pan bounds (never exposes edges), and per-image SQLite persistence across reloads.
        let screen = CGSize(width: 402, height: 874)
        for sample in [
            CGSize(width: 540, height: 1200),  // narrower than 9:19.5 (would show side bars if scaledToFit!)
            CGSize(width: 941, height: 1672),  // 9:16 portrait
            CGSize(width: 1024, height: 1536), // 2:3 poster
            CGSize(width: 1199, height: 1312)  // near-square
        ] {
            let layout = ArtCropTransform.identity.layout(imageSize: sample, canvasSize: screen)
            XCTAssertGreaterThanOrEqual(layout.renderedSize.width, screen.width - 0.01)
            XCTAssertGreaterThanOrEqual(layout.renderedSize.height, screen.height - 0.01)
            // Aspect ratio strictly preserved (zero stretching)
            XCTAssertEqual(layout.renderedSize.width / layout.renderedSize.height, sample.width / sample.height, accuracy: 0.002)
        }

        // Pinch zoom + extreme pan stays strictly within clamped edge bounds
        let zoomed = ArtCropTransform.identity.applying(magnification: 1.6)
        XCTAssertEqual(zoomed.scale, 1.6, accuracy: 0.001)
        let panned = zoomed.applying(panDelta: CGSize(width: 5000, height: -5000), imageSize: CGSize(width: 941, height: 1672), canvasSize: screen)
        XCTAssertEqual(panned.offsetX, 1.0, accuracy: 0.001)
        XCTAssertEqual(panned.offsetY, -1.0, accuracy: 0.001)
        let pannedLayout = panned.layout(imageSize: CGSize(width: 941, height: 1672), canvasSize: screen)
        XCTAssertLessThanOrEqual(abs(pannedLayout.offset.width), pannedLayout.maxPan.width + 0.01)
        XCTAssertLessThanOrEqual(abs(pannedLayout.offset.height), pannedLayout.maxPan.height + 0.01)

        // Per-image persistence survives reopening YinqiStore
        store.setArtCropTransform(panned, for: 9001)
        let reloaded = YinqiStore(database: db, enableNetworkMonitor: false)
        XCTAssertEqual(reloaded.artCropTransform(for: 9001), panned)
        XCTAssertEqual(reloaded.artCropTransform(for: 9002), .identity)
        // Reset removes transform cleanly
        reloaded.setArtCropTransform(.identity, for: 9001)
        let afterReset = YinqiStore(database: db, enableNetworkMonitor: false)
        XCTAssertEqual(afterReset.artCropTransform(for: 9001), .identity)
    }

    @MainActor
    func testHakoniwaAMLLMotionPhysicsBackgroundVocalsAndSongArtQuietZoneAnalyzer() throws {
        let layout = LyricStageLayout(heights: [0, 40, 0, 80, 40], spacing: 30)
        XCTAssertEqual(layout.tops, [0, 0, 70, 70, 180])
        XCTAssertEqual(layout.center(3), 110)
        XCTAssertEqual(layout.scrollRange, 20...200)
        XCTAssertEqual(LyricModel.posYSpringPolicy(isSeeking: true), .velvetSeek)
        XCTAssertGreaterThan(
            LyricModel.posYSpringPolicy(intervalMS: 150).stiffness,
            LyricModel.posYSpringPolicy(intervalMS: 800).stiffness
        )

        // 3) Word motion: sustained lift stays monotonically raised (>=1000ms), long-note bloom only for >=1000ms syllables
        let words = [
            LyricWord(offsetMS: 0, durationMS: 220, text: "茜"),
            LyricWord(offsetMS: 220, durationMS: 1300, text: "空")
        ]
        let mid = LyricModel.wordMotion(words: words, lineStartMS: 10_000, nowMS: 10_800, leadMS: 0)
        XCTAssertEqual(mid[0].progress, 1.0, accuracy: 0.001)
        XCTAssertGreaterThan(mid[0].lift, 0.85) // stays lifted, never snaps back down mid-line!
        XCTAssertEqual(mid[0].glow, 0.0, accuracy: 0.001) // short syllable has zero bloom
        XCTAssertGreaterThan(mid[1].glow, 0.60) // long note >=1000ms blooms warmly

        // 4) Interlude 2-phase exit: gentle inhale swell (>1.05) before collapsing (<0.70)
        let swell = LyricModel.interludeState(startMS: 0, untilMS: 10_000, nowMS: 9_500)
        XCTAssertGreaterThan(swell.scale, 1.05)
        XCTAssertFalse(swell.leaving)
        let collapse = LyricModel.interludeState(startMS: 0, untilMS: 10_000, nowMS: 9_920)
        XCTAssertLessThan(collapse.scale, 0.72)
        XCTAssertTrue(collapse.leaving)
        XCTAssertLessThan(collapse.containerOpacity, 0.35)

        // 5) Background vocals (bg) decode & concurrent overlapping vocal tails stay active in activeIndices
        let rawJSON = Data("""
        {"synced":true,"lines":[
          {"t":5000,"d":4000,"text":"主唱第一句","bg":[{"t":7200,"d":2400,"text":"(和声尾音)"}]},
          {"t":8000,"d":3000,"text":"副唱抢拍第二句","duet":true}
        ]}
        """.utf8)
        let doc = try JSONDecoder().decode(LyricsDocument.self, from: rawJSON)
        let items = LyricModel.buildItems(from: doc)
        let firstLine = items.first(where: \.isPlayableLine)
        XCTAssertEqual(firstLine?.backgroundVocals.first?.text, "(和声尾音)")
        XCTAssertEqual(firstLine?.endMS ?? 0, 9600, accuracy: 1) // extended by bg vocal tail!
        let overlap = LyricModel.activeIndices(in: items, atSeconds: 8.5, offsetSeconds: 0)
        XCTAssertEqual(overlap.active.count, 2) // both overlapping lines remain crisp!

        // Bright sky uses charcoal ink, while the dark foreground uses warm white.
        let w = 36, h = 72
        var brightSkyPixels = [UInt8](repeating: 0, count: w * h * 4)
        for y in 0..<h {
            for x in 0..<w {
                let idx = (y * w + x) * 4
                if y < h / 2 {
                    // Calm bright pale paper sky (luma ~ 0.92, near-zero gradient)
                    brightSkyPixels[idx] = 240
                    brightSkyPixels[idx + 1] = 236
                    brightSkyPixels[idx + 2] = 228
                } else {
                    // Busy dark checkerboard foreground in bottom half
                    let v: UInt8 = ((x + y) % 2 == 0) ? 28 : 118
                    brightSkyPixels[idx] = v
                    brightSkyPixels[idx + 1] = v
                    brightSkyPixels[idx + 2] = v
                }
                brightSkyPixels[idx + 3] = 255
            }
        }
        let skyProfile = SongArtAnalyzer.analyzePixels(rgba: brightSkyPixels, width: w, height: h)
        XCTAssertEqual(skyProfile.topSky.ink, .charcoalInk)
        XCTAssertEqual(skyProfile.bottomStage.ink, .warmWhite)

        // Server lyric_side override takes precedence for vertical tategaki edge
        let leftOverride = SongArtAnalyzer.analyzePixels(rgba: brightSkyPixels, width: w, height: h, serverLyricSide: "left")
        XCTAssertEqual(leftOverride.preferredEdge, .leading)
    }

    func testAstraAuditRegressionsRadioHandoffYouTubeCropAndResume() throws {
        // 1) RadioBatchResponse decodes real backend station OBJECT + prompt_spec (and legacy string fallback)
        let radioObjectJSON = Data("""
        {
          "station": {"id": "personal", "title": "私人电台", "kind": "personal", "style": "balanced"},
          "style": "balanced",
          "prompt_spec": {"title": "深夜吉他", "style": "explore"},
          "songs": [{"id": "s1", "title": "花鳥風月", "artist": "SEKAI NO OWARI", "album": "ENT", "duration": 300}]
        }
        """.utf8)
        let radioObj = try JSONDecoder().decode(RadioBatchResponse.self, from: radioObjectJSON)
        XCTAssertEqual(radioObj.station?.id, "personal")
        XCTAssertEqual(radioObj.stationID, "personal")
        XCTAssertEqual(radioObj.songs.count, 1)
        XCTAssertNotNil(radioObj.promptSpecJSON)

        let radioLegacyJSON = Data("""
        {"station": "theme-night", "style": "explore", "songs": []}
        """.utf8)
        let radioLegacy = try JSONDecoder().decode(RadioBatchResponse.self, from: radioLegacyJSON)
        XCTAssertEqual(radioLegacy.stationID, "theme-night")

        // 2) YouTubePlanResponse decodes nested plan.name/artist + alreadyInLibrary
        let ytJSON = Data("""
        {"ok":true,"alreadyInLibrary":true,"plan":{"name":"夜の踊り子","artist":"サカナクション","album":"sakanaction"}}
        """.utf8)
        let yt = try JSONDecoder().decode(YouTubePlanResponse.self, from: ytJSON)
        XCTAssertEqual(yt.resolvedTitle, "夜の踊り子")
        XCTAssertEqual(yt.resolvedArtist, "サカナクション")
        XCTAssertTrue(yt.isAlreadyInLibrary)

        // 3) Long queue handoff window keeps song #101 aligned at windowed[index]
        let longQueue = (0..<150).map { (i: Int) in
            Song(id: "s\(i)", title: "Track \(i)", artist: "A", album: "Alb", duration: 200,
                 suffix: "flac", bitRate: 900, coverArt: nil, artistId: nil, albumId: nil, track: i, year: nil, starred: false, size: nil, playCount: 0)
        }
        let win = MusicHTTP.handoffWindow(queue: longQueue, queueIndex: 101, limit: 80)
        XCTAssertEqual(win.songs.count, 80)
        XCTAssertEqual(win.songs[win.index].id, "s101")

        // 4) ScrobbleOutboxItem persists two-stage playRecorded + endedMS
        let outboxItem = ScrobbleOutboxItem(
            id: "11111111-2222-4333-8444-555555555555",
            song: longQueue[0], duration: 200, listened: 180, position: 185,
            reason: "ended", resumed: false, startedMS: 1_700_000_000_000,
            endedMS: 1_700_000_180_000, shouldScrobbleLibrary: true, playRecorded: true
        )
        let encodedOutbox = try JSONEncoder().encode(outboxItem)
        let decodedOutbox = try JSONDecoder().decode(ScrobbleOutboxItem.self, from: encodedOutbox)
        XCTAssertTrue(decodedOutbox.playRecorded)
        XCTAssertEqual(decodedOutbox.endedMS ?? 0, 1_700_000_180_000, accuracy: 1)

        // 5) PlaybackStorage preserves repeatMode, shuffleEnabled, unshuffledSongs, and fast savePosition
        let suiteName = "yinqi.test.storage.\(UUID().uuidString)"
        let defaults = UserDefaults(suiteName: suiteName)!
        defer { defaults.removePersistentDomain(forName: suiteName) }
        let storage = PlaybackStorage(defaults: defaults)
        let snap = QueueSnapshot(
            songs: Array(longQueue.prefix(3)), index: 1, position: 12,
            repeatMode: .all, shuffleEnabled: true, unshuffledSongs: Array(longQueue.prefix(3).reversed())
        )
        storage.save(snap)
        storage.savePosition(77.5, songID: "s1")
        let restored = storage.load()
        XCTAssertEqual(restored.repeatMode, .all)
        XCTAssertEqual(restored.shuffleEnabled, true)
        XCTAssertEqual(restored.unshuffledSongs?.first?.id, "s2")
        XCTAssertEqual(restored.position, 77.5, accuracy: 0.01)

        // 7) Crop-aware SongArtAnalyzer flips ink when zooming/panning bright top sky into dark bottom forest
        let img = PlatformGraphics.renderImage(size: CGSize(width: 200, height: 400)) { ctx in
            ctx.setFillColor(CGColor(red: 0.96, green: 0.94, blue: 0.90, alpha: 1))
            ctx.fill(CGRect(x: 0, y: 0, width: 200, height: 200))
            ctx.setFillColor(CGColor(red: 0.09, green: 0.11, blue: 0.13, alpha: 1))
            ctx.fill(CGRect(x: 0, y: 200, width: 200, height: 200))
        }
        let canvas = CGSize(width: 200, height: 400)
        let fullProf = SongArtAnalyzer.computeSync(image: img, crop: .identity, canvasSize: canvas)
        XCTAssertEqual(fullProf.topSky.ink, .charcoalInk)
        let pannedToDark = SongArtAnalyzer.computeSync(
            image: img,
            crop: ArtCropTransform(scale: 2.2, offsetX: 0, offsetY: -1.0),
            canvasSize: canvas
        )
        XCTAssertEqual(pannedToDark.topSky.ink, .warmWhite)
    }

    @MainActor
    func testForegroundSongArtRefreshNeverAutoSubmitsDrawAndClearsSpinnerOnSuccessOrFailure() async throws {
        let db = try LibraryDatabase()
        let store = YinqiStore(database: db, enableNetworkMonitor: false)
        store.currentSongArtSongID = "song-fg"
        store.currentSongArtActiveJobs = 1
        store.pendingUserSongArtDraws["song-fg"] = PendingSongArtDraw(isPortrait: true, baselineImageIDs: [])

        // 1. 切回前台时只走只读拉取，绝不自动重新提交绘制；后端回报失败时清晰提示并立刻停止转圈
        var fetchCount = 0
        await store.refreshSongArtOnForeground(songID: "song-fg") { id in
            fetchCount += 1
            XCTAssertEqual(id, "song-fg")
            return SongArtImagesResponse(
                ok: true, images: [], activeJobs: 0, recentError: "服务重启时这张曲绘未完成"
            )
        }
        XCTAssertEqual(fetchCount, 1)
        XCTAssertFalse(store.isDrawingSongArt)
        XCTAssertEqual(store.currentSongArtActiveJobs, 0)
        XCTAssertEqual(store.currentSongArtRecentError, "服务重启时这张曲绘未完成")
        XCTAssertTrue(store.toast?.message.contains("曲绘未画成") == true)

        // 2. 再次切回前台且后端画好新图时，展示作品、清空旧错误并停止转圈
        store.currentSongArtActiveJobs = 1
        store.pendingUserSongArtDraws["song-fg"] = PendingSongArtDraw(isPortrait: true, baselineImageIDs: [])
        await store.refreshSongArtOnForeground(songID: "song-fg") { _ in
            fetchCount += 1
            return SongArtImagesResponse(
                ok: true,
                images: [SongArtImage(imageId: 4001, url: "/api/atelier/images/4001/image", width: 852, height: 1846, orientation: "portrait")],
                portraitCoverImageId: 4001,
                activeJobs: 0,
                recentError: ""
            )
        }
        XCTAssertEqual(fetchCount, 2)
        XCTAssertFalse(store.isDrawingSongArt)
        XCTAssertEqual(store.currentSongArtActiveJobs, 0)
        XCTAssertEqual(store.currentPortraitSongArtImages.count, 1)
        XCTAssertNil(store.currentSongArtRecentError)
        XCTAssertEqual(store.toast?.message, "新曲绘已画好")

        // 3. 切回前台时若后端仍在连续生成（第 1 张已出、还剩 1 张在途），保持生成中且不清掉 pending 跟踪
        store.currentSongArtActiveJobs = 2
        store.pendingUserSongArtDraws["song-fg"] = PendingSongArtDraw(isPortrait: true, baselineImageIDs: [4001])
        await store.refreshSongArtOnForeground(songID: "song-fg") { _ in
            fetchCount += 1
            return SongArtImagesResponse(
                ok: true,
                images: [
                    SongArtImage(imageId: 4002, url: "/api/atelier/images/4002/image", width: 852, height: 1846, orientation: "portrait"),
                    SongArtImage(imageId: 4001, url: "/api/atelier/images/4001/image", width: 852, height: 1846, orientation: "portrait")
                ],
                portraitCoverImageId: 4001,
                activeJobs: 1,
                recentError: ""
            )
        }
        XCTAssertEqual(fetchCount, 3)
        XCTAssertEqual(store.currentSongArtActiveJobs, 1)
        XCTAssertNotNil(store.pendingUserSongArtDraws["song-fg"])
        XCTAssertNil(store.currentSongArtRecentError)
        XCTAssertEqual(store.toast?.message, "新曲绘已画好")

        // 4. 全部完成后收口，此后无活跃任务且无待结单时，切回前台不发无谓请求
        await store.refreshSongArtOnForeground(songID: "song-fg") { _ in
            fetchCount += 1
            return SongArtImagesResponse(
                ok: true,
                images: [
                    SongArtImage(imageId: 4003, url: "/api/atelier/images/4003/image", width: 852, height: 1846, orientation: "portrait"),
                    SongArtImage(imageId: 4002, url: "/api/atelier/images/4002/image", width: 852, height: 1846, orientation: "portrait"),
                    SongArtImage(imageId: 4001, url: "/api/atelier/images/4001/image", width: 852, height: 1846, orientation: "portrait")
                ],
                portraitCoverImageId: 4001,
                activeJobs: 0,
                recentError: ""
            )
        }
        XCTAssertEqual(fetchCount, 4)
        XCTAssertEqual(store.currentSongArtActiveJobs, 0)
        XCTAssertNil(store.pendingUserSongArtDraws["song-fg"])

        await store.refreshSongArtOnForeground(songID: "song-fg") { _ in
            fetchCount += 1
            return SongArtImagesResponse(ok: true, images: [], activeJobs: 0)
        }
        XCTAssertEqual(fetchCount, 4)
    }

    @MainActor
    func testSongArtTasteTagsDNAAndVisualPresetsInDemoMode() async throws {
        // 1) Taste tag taxonomy & JSON decoding on SongArtImage + SongArtGalleryItem
        XCTAssertEqual(SongArtTasteTag.positiveTags.count, 7)
        XCTAssertEqual(SongArtTasteTag.negativeTags.count, 6)
        XCTAssertEqual(SongArtTasteTag.normalized(["鞋袜戳", "画风绝", "画风绝", "非法标"]), ["画风绝", "鞋袜戳"])

        let imgJSON = Data(#"{"image_id":5001,"url":"/a.jpg","orientation":"portrait","rating":5,"taste_tags":["画风绝","鞋袜戳"],"defect_tags":[]}"#.utf8)
        let decodedImg = try JSONDecoder().decode(SongArtImage.self, from: imgJSON)
        XCTAssertEqual(decodedImg.tasteTags, ["画风绝", "鞋袜戳"])
        XCTAssertEqual(decodedImg.rating, 5)

        let db = try LibraryDatabase()
        let store = YinqiStore(database: db, enableNetworkMonitor: false)
        store.isDemoMode = true
        store.currentPortraitSongArtImages = [SongArtImage(imageId: 5001, url: "/a.jpg", orientation: "portrait")]
        store.songArtGallery = [
            SongArtGalleryItem(imageId: 5001, songId: "s1", title: "T", artist: "A", url: "/a.jpg", orientation: "portrait")
        ]

        // 2) saveSongArtFeedback updates tasteTags + defectTags + rating atomically
        let saved = await store.saveSongArtFeedback(
            imageID: 5001,
            tasteTags: ["鞋袜戳", "画风绝"],
            defectTags: [],
            rating: 5,
            archive: false,
            songID: "s1"
        )
        XCTAssertTrue(saved)
        XCTAssertEqual(store.currentPortraitSongArtImages.first?.tasteTags, ["画风绝", "鞋袜戳"])
        XCTAssertEqual(store.songArtGallery.first?.tasteTags, ["画风绝", "鞋袜戳"])
        XCTAssertEqual(store.songArtGallery.first?.starred, true)

        // 3) Taste DNA load / save / vision analyze
        await store.loadSongArtTasteDNA(force: true)
        XCTAssertEqual(store.songArtTasteDNA?.enabled, true)
        let savedDNA = await store.saveSongArtTasteDNA(enabled: true, summary: "清透暖光与自然私服", userNote: "日常私服优先")
        XCTAssertTrue(savedDNA)
        XCTAssertEqual(store.songArtTasteDNA?.source, "manual")
        XCTAssertEqual(store.songArtTasteDNA?.userNote, "日常私服优先")
        let analyzed = await store.analyzeSongArtTasteDNA()
        XCTAssertTrue(analyzed)
        XCTAssertEqual(store.songArtTasteDNA?.source, "vision")
        XCTAssertEqual(store.songArtTasteDNA?.userNote, "日常私服优先")

        // 4) Free visual presets: 8 dimensions (incl. ref_mode), select builtin, update draft, save & delete custom preset
        await store.loadSongArtVisualPresets(force: true)
        XCTAssertEqual(store.songArtVisualPresets?.catalog.count, 8)
        XCTAssertEqual(store.songArtVisualPresets?.catalog.last?.key, "ref_mode")
        XCTAssertEqual(store.songArtVisualPresets?.builtins.count, 5)

        let selectedBare = await store.selectSongArtVisualPreset(presetID: "preset_lounge_bare")
        XCTAssertTrue(selectedBare)
        XCTAssertEqual(store.songArtVisualPresets?.effectiveParams.socks, "barefoot")
        XCTAssertEqual(store.songArtVisualPresets?.effectiveParams.shoes, "barefoot")

        let customParams = SongArtVisualPresetParams(
            outfit: "classic_dress",
            socks: "frill_short",
            shoes: "mary_jane",
            proportion: "petite_55",
            framing: "full_body",
            angle: "high_angle",
            focus: "feet_shoes",
            refMode: "none"
        )
        let savedCustom = await store.saveCustomSongArtVisualPreset(name: "小巧古典全身", params: customParams)
        XCTAssertTrue(savedCustom)
        XCTAssertEqual(store.songArtVisualPresets?.summary, "小巧古典全身")
        XCTAssertEqual(store.songArtVisualPresets?.effectiveParams.refMode, "none")
        let customID = try XCTUnwrap(store.songArtVisualPresets?.state.custom.first?.id)

        let deletedCustom = await store.deleteCustomSongArtVisualPreset(presetID: customID)
        XCTAssertTrue(deletedCustom)
        XCTAssertEqual(store.songArtVisualPresets?.state.activeId, "preset_auto")
        XCTAssertEqual(store.songArtVisualPresets?.state.custom.count, 0)
    }

    func testMCPBearerFallback401MapsTo404AndPreservesSession() async throws {
        let url = URL(string: "https://hakoniwa.example.com/api/music/song-art/presets")!

        // 1) 未上线接口落入服务端 MCP 兜底中间件：401 + WWW-Authenticate: Bearer -> 映射为 404（不触发掉登录）
        let bearerResp = try XCTUnwrap(HTTPURLResponse(
            url: url,
            statusCode: 401,
            httpVersion: "HTTP/1.1",
            headerFields: ["WWW-Authenticate": #"Bearer resource_metadata="https://hakoniwa.example.com/.well-known/oauth-protected-resource""#]
        ))
        XCTAssertEqual(MusicHTTP.mappedStatusCode(for: bearerResp), 404)

        // 2) 真实通行密钥会话过期：401 且无 Bearer challenge -> 保持 401
        let sessionExpiredResp = try XCTUnwrap(HTTPURLResponse(
            url: URL(string: "https://hakoniwa.example.com/api/music/song-art/taste-dna")!,
            statusCode: 401,
            httpVersion: "HTTP/1.1",
            headerFields: ["Content-Type": "application/json"]
        ))
        XCTAssertEqual(MusicHTTP.mappedStatusCode(for: sessionExpiredResp), 401)

        // 3) 端到端走过 MusicHTTP.send(_:) 验证实际抛出错误码
        let config = URLSessionConfiguration.ephemeral
        config.protocolClasses = [MockHTTPStatusProtocol.self]
        let http = MusicHTTP(configuration: config)

        MockHTTPStatusProtocol.setNextResponse(
            statusCode: 401,
            headers: ["WWW-Authenticate": #"Bearer resource_metadata="https://hakoniwa.example.com/.well-known/oauth-protected-resource""#]
        )
        do {
            _ = try await http.send(http.request(url, token: "hk_cookie_tok"))
            XCTFail("Expected HTTP error")
        } catch let err as MusicHTTPError {
            XCTAssertEqual(err, .status(404))
        }

        MockHTTPStatusProtocol.setNextResponse(statusCode: 401, headers: ["Content-Type": "application/json"])
        do {
            _ = try await http.send(http.request(url, token: "hk_cookie_tok"))
            XCTFail("Expected HTTP error")
        } catch let err as MusicHTTPError {
            XCTAssertEqual(err, .status(401))
        }
    }
}

private final class MockHTTPStatusProtocol: URLProtocol, @unchecked Sendable {
    private static let lock = NSLock()
    private static var nextStatus = 500
    private static var nextHeaders: [String: String] = [:]

    static func setNextResponse(statusCode: Int, headers: [String: String]) {
        lock.withLock {
            nextStatus = statusCode
            nextHeaders = headers
        }
    }

    override class func canInit(with request: URLRequest) -> Bool { true }
    override class func canonicalRequest(for request: URLRequest) -> URLRequest { request }

    override func startLoading() {
        let (status, headers) = Self.lock.withLock { (Self.nextStatus, Self.nextHeaders) }
        guard let url = request.url,
              let response = HTTPURLResponse(url: url, statusCode: status, httpVersion: "HTTP/1.1", headerFields: headers) else {
            client?.urlProtocol(self, didFailWithError: MusicHTTPError.invalidResponse)
            return
        }
        client?.urlProtocol(self, didReceive: response, cacheStoragePolicy: .notAllowed)
        client?.urlProtocol(self, didLoad: Data(#"{"error":"unauthorized"}"#.utf8))
        client?.urlProtocolDidFinishLoading(self)
    }

    override func stopLoading() {}
}
