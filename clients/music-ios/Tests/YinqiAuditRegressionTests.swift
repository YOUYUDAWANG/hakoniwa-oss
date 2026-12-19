import Foundation
import XCTest
@testable import Yinqi

final class YinqiAuditRegressionTests: XCTestCase {
    func testBackendModelContractFixesDecodeCleanly() throws {
        let pickJSON = Data("""
        {"day":"2026-12-06","title":"今日之选","line":"轻摇滚漫步","songs":[{"id":"s1","title":"A","artist":"B","album":"C","hot":2,"plays":41,"recBatch":"b-9","recSurface":"daily","onlineAlbumId":"oa-1"}]}
        """.utf8)
        let pick = try JSONDecoder().decode(DailyPick.self, from: pickJSON)
        XCTAssertEqual(pick.date, "2026-12-06")
        XCTAssertEqual(pick.note, "轻摇滚漫步")
        XCTAssertEqual(pick.songs?.first?.hot, 2)
        XCTAssertEqual(pick.songs?.first?.plays, 41)
        XCTAssertEqual(pick.songs?.first?.recBatch, "b-9")
        XCTAssertEqual(pick.songs?.first?.recSurface, "daily")
        XCTAssertEqual(pick.songs?.first?.onlineAlbumId, "oa-1")

        let card = try JSONDecoder().decode(OnlineCard.self, from: Data("""
        {"id":"yt-1","title":"Album X","type":"album","provider":"youtube"}
        """.utf8))
        XCTAssertEqual(card.type, "album")

        let hist = HistoryEntry(songID: "online:youtube:abc", title: "T", artist: "A", album: "", albumId: nil, duration: 200, at: "now")
        XCTAssertEqual(hist.resolvedCoverID, "online:youtube:abc")

        let broughtData = Data("""
        {"on":true,"available":true,"left":1,"songs":[
            {"id":1,"ref":"netease:1","title":"Ok","artist":"A","why":"w","status":"in_library","library_id":"lib-77","day":"today"},
            {"id":2,"ref":"netease:2","title":"Dead","artist":"A","why":"w","status":"withdrawn"},
            {"id":3,"ref":"netease:3","title":"Ref","artist":"A","why":"w","status":"refused"},
            {"id":4,"ref":"netease:4","title":"Err","artist":"A","why":"w","status":"failed"}
        ]}
        """.utf8)
        let brought = try JSONDecoder().decode(BroughtResponse.self, from: broughtData)
        XCTAssertEqual(brought.songs.count, 1)
        XCTAssertEqual(brought.songs.first?.playableSong.coverArt, "mf-lib-77")

        let job = try JSONDecoder().decode(IngestJob.self, from: Data("""
        {"id":"j1","title":"Song","artist":"Art","status":"needs_metadata","controlReason":"需确认专辑"}
        """.utf8))
        XCTAssertEqual(job.statusLabel, "需补信息")
        XCTAssertEqual(job.detail, "需确认专辑")

        let artist = try JSONDecoder().decode(MergedArtistResponse.self, from: Data("""
        {"artist":{"id":"ar-1","name":"ヨルシカ"},"songs":[],"albums":[]}
        """.utf8))
        XCTAssertEqual(artist.name, "ヨルシカ")
    }

    func testLyricCandidateAndCreditIntroInterludeAnchor() throws {
        let cand = try JSONDecoder().decode(LyricCandidate.self, from: Data("""
        {"id":"c1","source":"ncm","source_name":"网易云音乐","sub":true,"synced":true}
        """.utf8))
        XCTAssertEqual(cand.hasTranslation, true)
        XCTAssertEqual(cand.sourceLabel, "网易云音乐")

        let longIntroDoc = LyricsDocument(synced: true, lines: [
            LyricLinePayload(t: 500, text: "作词：张三", d: 1500),
            LyricLinePayload(t: 14000, text: "第一句歌词", d: 3000)
        ])
        let items = LyricModel.buildItems(from: longIntroDoc)
        XCTAssertEqual(items.count, 3)
        if case .interlude(let until) = items[1].kind {
            XCTAssertEqual(until, 14000)
            XCTAssertEqual(items[1].startMS, 2000)
        } else {
            XCTFail("Expected interlude anchored after leading credit and before first sung line")
        }
    }

    func testCJKDetectionAndCropTransformClamp() {
        #if os(iOS)
        XCTAssertTrue(ArtPhraseSplitter.containsCJK("我的 love song 很好听"))
        XCTAssertTrue(ArtPhraseSplitter.containsCJK("変わらない光を胸に抱きしめて"))
        XCTAssertFalse(ArtPhraseSplitter.containsCJK("I miss my love song tonight"))
        #endif

        let panBefore = ArtCropTransform(scale: 1.0, offsetX: 0.8, offsetY: -0.6)
        let aspectMatched = panBefore.clamped(imageSize: CGSize(width: 786, height: 1704), canvasSize: CGSize(width: 393, height: 852))
        XCTAssertEqual(aspectMatched.offsetX, 0)
        XCTAssertEqual(aspectMatched.offsetY, 0)
        XCTAssertTrue(aspectMatched.isIdentity)

        let tallLandscape = panBefore.clamped(imageSize: CGSize(width: 900, height: 1600), canvasSize: CGSize(width: 393, height: 852))
        XCTAssertEqual(tallLandscape.offsetX, 0.8)
        XCTAssertEqual(tallLandscape.offsetY, 0)
    }

    @MainActor
    func testStoreStarOverridesCoverOrderingSameSizeArtAndMigration() throws {
        let db = try LibraryDatabase()
        let encodedOld = String(decoding: try JSONEncoder().encode(["online:youtube:old1"]), as: UTF8.self)
        db.setMeta("online_starred_ids", value: encodedOld)

        let store = YinqiStore(database: db, enableNetworkMonitor: false)
        let migratedSong = Song(id: "online:youtube:old1", title: "Old", artist: "A", album: "", starred: false)
        XCTAssertTrue(store.isStarred(migratedSong))

        let likedOnServer = Song(id: "online:youtube:yt2", title: "YT", artist: "A", album: "", starred: true)
        XCTAssertTrue(store.isStarred(likedOnServer))
        store.toggleFavorite(likedOnServer)
        XCTAssertFalse(store.isStarred(likedOnServer))

        let imgs = [
            SongArtImage(imageId: 101, url: "/101"),
            SongArtImage(imageId: 102, url: "/102"),
            SongArtImage(imageId: 103, url: "/103")
        ]
        XCTAssertEqual(YinqiStore.prioritizingCover(103, in: imgs).map(\.imageId), [103, 101, 102])
        XCTAssertEqual(YinqiStore.prioritizingCover(999, in: imgs).map(\.imageId), [101, 102, 103])

        store.currentSongArtSongID = "song-rep"
        store.pendingUserSongArtDraws["song-rep"] = PendingSongArtDraw(isPortrait: true, baselineImageIDs: [10])
        store.applySongArtResponse(SongArtImagesResponse(
            ok: true,
            images: [SongArtImage(imageId: 20, url: "/20", width: 800, height: 1600, orientation: "portrait")],
            portraitCoverImageId: 20,
            activeJobs: 0
        ))
        XCTAssertEqual(store.toast?.message, "新曲绘已画好")
    }

    @MainActor
    func testPlayerQueueLifecycleCacheHasLocalTargetAndDatabasePlaylistEntries() throws {
        let db = try LibraryDatabase()
        let s1 = Song(id: "s1", title: "One", artist: "ヨルシカ", album: "Al")
        let s2 = Song(id: "s2", title: "Two", artist: "ヨルシカ", album: "Al")
        try db.replaceCatalog(CatalogSnapshot(
            version: "v1",
            songs: [s1, s2],
            albums: [],
            artists: [],
            playlists: [Playlist(id: "pl-1", name: "MyList", songCount: 3, duration: 300, coverArt: nil, comment: nil, songIds: ["s1", "s2", "s1"])]
        ))
        let entries = db.playlistEntries("pl-1")
        XCTAssertEqual(entries.map(\.position), [0, 1, 2])
        XCTAssertEqual(entries.map(\.song.id), ["s1", "s2", "s1"])

        #if os(iOS)
        let menu = SongMenuSpec.groups(for: s1, context: SongMenuContext(currentArtistName: "ヨルシカ"))
        XCTAssertFalse(menu.flatMap(\.actions).contains(where: {
            if case .goToArtist = $0 { return true }
            if case .lookupArtist = $0 { return true }
            return false
        }))
        #endif

        let defaults = try XCTUnwrap(UserDefaults(suiteName: "YinqiAudit.\(UUID())"))
        defer { defaults.removeObject(forKey: "playback.queue") }
        let player = MusicPlayer(
            storage: PlaybackStorage(defaults: defaults),
            log: ProbeLog(directory: FileManager.default.temporaryDirectory.appending(component: UUID().uuidString)),
            integrateWithSystem: false,
            initialSignedIn: true,
            resolve: { _, _ in throw MusicHTTPError.invalidResponse },
            cover: { _ in nil },
            onUnauthorized: {}
        )
        player.replaceQueue([s1, s2], at: 0, radioStationID: "personal", radioTitle: "私人")
        player.keepOnlyCurrentSong()
        XCTAssertEqual(player.queue.songs.map(\.id), ["s1"])
        player.restoreFromHandoff(HandoffPayload(device: "mac", song: s2, queue: [s1, s2], queueIndex: 1, position: 42, duration: 200, status: "paused", repeat: "one", updatedAt: nil), play: false)
        XCTAssertNil(player.activeRadioStationID)
        XCTAssertFalse(player.shuffleEnabled)
        XCTAssertEqual(player.current?.id, "s2")
        player.removeQueueItem(at: 1)
        player.removeQueueItem(at: 0)
        XCTAssertTrue(player.queue.songs.isEmpty)
        XCTAssertNil(player.activeRadioStationID)

        let audioDir = FileManager.default.temporaryDirectory.appending(component: UUID().uuidString)
        defer { try? FileManager.default.removeItem(at: audioDir) }
        let cache = AudioCacheManager(
            db: db,
            directory: audioDir,
            resolveTarget: { _, _ in throw MusicHTTPError.invalidResponse },
            fetchFile: { _ in throw MusicHTTPError.invalidResponse }
        )
        XCTAssertFalse(cache.hasLocalTarget(for: s1, network: .wifi))
        cache.wifiOnlyDownloads = false
        XCTAssertFalse(cache.wifiOnlyDownloads)
    }

    @MainActor
    func testPolish100Regressions_DefectsRatingAdjacentMenuAndRadioPersistence() async throws {
        // 1) Rating downgrade from 5 -> 3 clears starred (matches backend) & withCoverFlag preserves defectTags
        let item = SongArtGalleryItem(
            imageId: 501, songId: "s1", title: "T", artist: "A", url: "/x.jpg",
            starred: true, orientation: "portrait", rating: 5, defectTags: ["手/多指"]
        )
        let downgraded = item.withRating(3)
        XCTAssertFalse(downgraded.starred)
        XCTAssertEqual(downgraded.rating, 3)
        XCTAssertEqual(downgraded.withCoverFlag(true).defectTags, ["手/多指"])

        // 2) saveSongArtDefects rejects archive=true with empty tags
        let db = try LibraryDatabase()
        let store = YinqiStore(database: db, enableNetworkMonitor: false)
        store.isDemoMode = true
        let rejected = await store.saveSongArtDefects(imageID: 501, defectTags: [], rating: 1, archive: true, songID: "s1")
        XCTAssertFalse(rejected)

        #if os(iOS)
        // 3) Adjacent art advancement selects next, or previous when removing tail
        let uiState = NowPlayingUIState()
        let imgs = [10, 20, 30].map { SongArtImage(imageId: $0, url: "/\($0).jpg", orientation: "portrait") }
        XCTAssertEqual(uiState.adjacentArtID(afterRemoving: 10, in: imgs), 20)
        XCTAssertEqual(uiState.adjacentArtID(afterRemoving: 20, in: imgs), 30)
        XCTAssertEqual(uiState.adjacentArtID(afterRemoving: 30, in: imgs), 20)
        XCTAssertNil(uiState.adjacentArtID(afterRemoving: 10, in: [imgs[0]]))

        // 4) Online song with onlineAlbumId exposes goToOnlineAlbum & hides ingestOnline when already ingested
        let onlineSong = Song(
            id: "online:netease:123", title: "Track", artist: "Artist", album: "OnlineAlb",
            provider: "netease", onlineAlbumId: "alb99"
        )
        let actions = SongMenuSpec.groups(
            for: onlineSong,
            context: SongMenuContext(isAlreadyIngested: true)
        ).flatMap(\.actions)
        XCTAssertTrue(actions.contains(.goToOnlineAlbum(provider: "netease", id: "alb99", title: "OnlineAlb")))
        XCTAssertFalse(actions.contains(.ingestOnline))
        #endif

        // 5) QueueSnapshot persists & restores radio metadata across cold launch
        let song = Song(id: "s1", title: "A", artist: "B", album: "C")
        let snap = QueueSnapshot(songs: [song], index: 0, position: 12, radioStationID: "personal", radioTitle: "私人电台")
        let encoded = try JSONEncoder().encode(snap)
        let restored = QueueSnapshot.restore(from: encoded)
        XCTAssertEqual(restored.radioStationID, "personal")
        XCTAssertEqual(restored.radioTitle, "私人电台")
    }

    @MainActor
    func testLiveRecommendations_TTLInterleaveDedupAndChronologicalRecent() async throws {
        // 1) OnlineHomeResponse decodes fm tracks and daily personalized playlists, and handles missing fm gracefully
        let jsonWithFM = """
        {
          "available": true,
          "accounts": {"netease": {"loggedIn": true, "nickname": "nagarekumo"}},
          "daily": {"tracks": [{"id": "online:netease:1", "title": "日推曲", "artist": "花譜", "album": ""}],
                    "items": [{"id": "p1", "title": "私人雷达", "type": "playlist"}]},
          "fm": {"tracks": [{"id": "online:netease:2", "title": "漫游新歌", "artist": "鎖那", "album": ""}]},
          "myPlaylists": {"items": []},
          "playlists": {"items": []},
          "newAlbums": {"items": []},
          "newSongs": {"tracks": []}
        }
        """.data(using: .utf8)!
        let decoded = try JSONDecoder().decode(OnlineHomeResponse.self, from: jsonWithFM)
        XCTAssertEqual(decoded.fm.tracks.map(\.title), ["漫游新歌"])
        XCTAssertEqual(decoded.daily.items.map(\.title), ["私人雷达"])

        let jsonWithoutFM = """
        {"available": true, "accounts": {}, "daily": {}, "myPlaylists": {}, "playlists": {}, "newAlbums": {}, "newSongs": {}}
        """.data(using: .utf8)!
        let decodedLegacy = try JSONDecoder().decode(OnlineHomeResponse.self, from: jsonWithoutFM)
        XCTAssertTrue(decodedLegacy.fm.tracks.isEmpty)

        // 2) Recommendation staleness TTL: fresh within 15 min, stale after 15 min, force always refreshes
        let base = Date(timeIntervalSince1970: 1_700_000_000)
        XCTAssertFalse(YinqiStore.shouldRefreshRecommendation(hasData: true, lastFetchedAt: base, now: base.addingTimeInterval(600)))
        XCTAssertTrue(YinqiStore.shouldRefreshRecommendation(hasData: true, lastFetchedAt: base, now: base.addingTimeInterval(900)))
        XCTAssertTrue(YinqiStore.shouldRefreshRecommendation(hasData: true, lastFetchedAt: base, now: base.addingTimeInterval(10), force: true))
        XCTAssertTrue(YinqiStore.shouldRefreshRecommendation(hasData: false, lastFetchedAt: base, now: base))

        // 3) liveHomeRecommendations interleaves YTM + NetEase FM and deduplicates by title+artist across sources
        let db = try LibraryDatabase()
        let store = YinqiStore(database: db, enableNetworkMonitor: false)
        store.ytmHome = OnlinePageBucket(sections: [
            OnlinePageSection(title: "毎日のおすすめ", tracks: [
                Song(id: "online:youtube:aaa11111111", title: "夜と青", artist: "supercell", album: ""),
                Song(id: "online:youtube:bbb22222222", title: "ピース", artist: "いよわ", album: "")
            ])
        ])
        store.neteaseFMSongs = [
            Song(id: "online:netease:9001", title: "夜と青", artist: "supercell", album: ""), // duplicate of YTM track
            Song(id: "online:netease:9002", title: "可愛くなりたい", artist: "鎖那", album: "")
        ]
        let live = store.liveHomeRecommendations
        XCTAssertEqual(live.map(\.title), ["夜と青", "可愛くなりたい", "ピース"])

        // 3b) Cross-day dailyPick staleness & excluded-head rotation
        let tokyo = TimeZone(identifier: "Asia/Tokyo")!
        let dec18 = ISO8601DateFormatter().date(from: "2026-12-18T00:05:00+09:00")!
        XCTAssertTrue(YinqiStore.isDailyPickStale(
            DailyPick(date: "2026-12-17", title: "今日精选", note: nil, songs: [
                Song(id: "online:youtube:old11111111", title: "昨日歌", artist: "A", album: "")
            ]),
            now: dec18,
            timeZone: tokyo
        ))
        XCTAssertFalse(YinqiStore.isDailyPickStale(
            DailyPick(date: "2026-12-18", title: "今日精选", note: nil, songs: [
                Song(id: "online:youtube:new11111111", title: "今日歌", artist: "B", album: "")
            ]),
            now: dec18,
            timeZone: tokyo
        ))
        store.liveHomeExcludedHeadIDs = ["online:youtube:aaa11111111"]
        XCTAssertEqual(store.liveHomeRecommendations.first?.id, "online:netease:9002")
        store.liveHomeExcludedHeadIDs = []

        // 3b2) recordLiveHomeHeadForRotation tracks full visible page (10 on macOS, 6 on iOS)
        let manySongs = (0..<14).map { idx in
            Song(id: "online:youtube:rot\(String(format: "%08d", idx))", title: "轮换曲\(idx)", artist: "歌手\(idx)", album: "")
        }
        store.ytmHome = OnlinePageBucket(sections: [OnlinePageSection(title: "曲のミックス", tracks: manySongs)])
        store.neteaseFMSongs = []
        store.recordLiveHomeHeadForRotation()
        #if os(macOS)
        XCTAssertEqual(store.liveHomeExcludedHeadIDs.count, 10)
        XCTAssertEqual(store.liveHomeRecommendations.first?.id, "online:youtube:rot00000010")
        #else
        XCTAssertEqual(store.liveHomeExcludedHeadIDs.count, 6)
        XCTAssertEqual(store.liveHomeRecommendations.first?.id, "online:youtube:rot00000006")
        #endif
        store.liveHomeExcludedHeadIDs = []

        // 3c) Static NetEase newSongs charts do not impersonate personalized NetEase roaming when logged out
        store.neteaseFMSongs = []
        store.onlineHome = try JSONDecoder().decode(OnlineHomeResponse.self, from: """
        {
          "available": true,
          "accounts": {},
          "daily": {"tracks": []},
          "fm": {"tracks": []},
          "myPlaylists": {},
          "playlists": {},
          "newAlbums": {},
          "newSongs": {"tracks": [{"id": "online:netease:777", "title": "榜单新歌", "artist": "榜一", "album": ""}]}
        }
        """.data(using: .utf8)!)
        XCTAssertTrue(store.neteaseLiveDiscoveryTracks.isEmpty)

        // 3d) Remote handoff gate: never prompt while playing, never self-handoff on same Mac, never show stale/0:00 web shell
        let nowHandoff = ISO8601DateFormatter().date(from: "2026-12-18T09:10:00+09:00")!
        let realSong = Song(id: "s-real", title: "転がる岩、君に朝が降る", artist: "結束バンド", album: "")
        let staleWebHandoff = HandoffPayload(
            device: "desktop",
            song: Song(id: "s-old", title: "サマースクール", artist: "SEAPOOL", album: ""),
            queue: [],
            queueIndex: 0,
            position: 0,
            duration: 210,
            status: "paused",
            repeat: "off",
            updatedAt: "2026-12-18T09:05:00+09:00"
        )
        XCTAssertEqual(staleWebHandoff.deviceLabel, "网页")
        XCTAssertFalse(YinqiStore.shouldPresentRemoteHandoff(
            staleWebHandoff,
            localDeviceID: "demo_usernomacbook-air-3 · f8f5",
            localModelName: "demo_usernomacbook-air-3",
            isLocalPlaying: false,
            localSongID: realSong.id,
            localPosition: 149,
            lastLocalMutationAt: .distantPast,
            dismissedKey: nil,
            now: nowHandoff
        ))
        let sameMacOtherSession = HandoffPayload(
            device: "demo_usernomacbook-air-3 · 1234",
            song: realSong,
            queue: [realSong],
            queueIndex: 0,
            position: 90,
            duration: 271,
            status: "paused",
            repeat: "off",
            updatedAt: "2026-12-18T09:09:00+09:00"
        )
        XCTAssertFalse(YinqiStore.shouldPresentRemoteHandoff(
            sameMacOtherSession,
            localDeviceID: "demo_usernomacbook-air-3 · f8f5",
            localModelName: "demo_usernomacbook-air-3",
            isLocalPlaying: false,
            localSongID: nil,
            localPosition: 0,
            lastLocalMutationAt: .distantPast,
            dismissedKey: nil,
            now: nowHandoff
        ))
        let phoneHandoff = HandoffPayload(
            device: "iPhone18,1 · a1b2",
            song: realSong,
            queue: [realSong],
            queueIndex: 0,
            position: 94,
            duration: 271,
            status: "paused",
            repeat: "off",
            updatedAt: "2026-12-18T09:09:00+09:00"
        )
        XCTAssertTrue(YinqiStore.shouldPresentRemoteHandoff(
            phoneHandoff,
            localDeviceID: "demo_usernomacbook-air-3 · f8f5",
            localModelName: "demo_usernomacbook-air-3",
            isLocalPlaying: false,
            localSongID: nil,
            localPosition: 0,
            lastLocalMutationAt: .distantPast,
            dismissedKey: nil,
            now: nowHandoff
        ))
        XCTAssertFalse(YinqiStore.shouldPresentRemoteHandoff(
            phoneHandoff,
            localDeviceID: "demo_usernomacbook-air-3 · f8f5",
            localModelName: "demo_usernomacbook-air-3",
            isLocalPlaying: true,
            localSongID: "other-song",
            localPosition: 10,
            lastLocalMutationAt: .distantPast,
            dismissedKey: nil,
            now: nowHandoff
        ))

        // 4) liveRecentPlayedSongs reflects chronological history entries rather than static top play_count
        store.historyEntries = [
            HistoryEntry(songID: "online:youtube:new1", title: "刚听的歌", artist: "花譜", album: "", albumId: nil, duration: 200, at: "2026-12-07T00:10:00Z"),
            HistoryEntry(songID: "online:youtube:new1", title: "刚听的歌", artist: "花譜", album: "", albumId: nil, duration: 200, at: "2026-12-07T00:05:00Z"),
            HistoryEntry(songID: "online:netease:new2", title: "上一首歌", artist: "理芽", album: "", albumId: nil, duration: 210, at: "2026-12-07T00:01:00Z")
        ]
        XCTAssertEqual(store.liveRecentPlayedSongs.map(\.title), ["刚听的歌", "上一首歌"])
    }

    @MainActor
    func testUXPolishOnlinePaginationSimilarRadioAndInstantRecentHistory() throws {
        // 1) OnlinePageBucket decodes pagination metadata (nextOffset & total)
        let pageJSON = """
        {
          "title": "网易云热歌榜",
          "tracks": [{"id": "online:netease:1", "title": "Song 1", "artist": "A", "album": ""}],
          "nextOffset": 30,
          "total": 200
        }
        """.data(using: .utf8)!
        let bucket = try JSONDecoder().decode(OnlinePageBucket.self, from: pageJSON)
        XCTAssertEqual(bucket.nextOffset, 30)
        XCTAssertEqual(bucket.total, 200)

        // 2) Online songs expose playSimilar, ingestOnline, and goToOnlineAlbum in unified song menu
        let onlineSong = Song(
            id: "online:youtube:dQw4w9WgXcQ",
            title: "Never Gonna Give You Up",
            artist: "Rick Astley、Guest",
            album: "Whenever You Need Somebody",
            provider: "youtube",
            onlineAlbumId: "ytm:MPREb_123"
        )
        #if os(iOS)
        let actions = SongMenuSpec.groups(
            for: onlineSong,
            context: SongMenuContext(isCurrentPlaying: true, hideFavoriteButton: true, showAvoid: true)
        ).flatMap(\.actions)
        XCTAssertTrue(actions.contains(.playSimilar))
        XCTAssertTrue(actions.contains(.ingestOnline))
        XCTAssertTrue(actions.contains(.avoidSong))
        #endif
        XCTAssertEqual(YinqiStore.youtubeVideoID(for: onlineSong), "dQw4w9WgXcQ")
        XCTAssertEqual(YinqiStore.similarRadioQuery(for: onlineSong), "Never Gonna Give You Up Rick Astley")

        let neteaseSong = Song(id: "online:netease:12345", title: "晴る", artist: "ヨルシカ / n-buna", album: "")
        XCTAssertNil(YinqiStore.youtubeVideoID(for: neteaseSong))
        XCTAssertEqual(YinqiStore.similarRadioQuery(for: neteaseSong), "晴る ヨルシカ")

        // 3) recordLocalRecentPlay prepends played track immediately and deduplicates
        let db = try LibraryDatabase()
        let store = YinqiStore(database: db, enableNetworkMonitor: false)
        store.recordLocalRecentPlay(neteaseSong)
        store.recordLocalRecentPlay(onlineSong)
        store.recordLocalRecentPlay(neteaseSong)
        XCTAssertEqual(store.liveRecentPlayedSongs.map(\.id), [neteaseSong.id, onlineSong.id])
    }

    @MainActor
    func testSongArtV2LayoutsColophonStoryPayloadAndDefaultSettings() throws {
        // 1) Three presentation layouts cycle cleanly
        XCTAssertEqual(SongArtPresentationLayout.cinema.next, .gallery)
        XCTAssertEqual(SongArtPresentationLayout.gallery.next, .split)
        XCTAssertEqual(SongArtPresentationLayout.split.next, .cinema)

        // 2) Colophon variations distribute deterministically across songs
        let styles = Set(["s1", "s2", "s3", "s4", "s5", "s6", "s7", "s8", "s9"].map {
            SongArtColophonStyle.resolved(forSongID: $0, imageID: 42, lyricStyleIsVertical: false)
        })
        XCTAssertEqual(styles.count, 3)

        // 3) Story create payload forwards album_id, style_pool, cast, subject, outfit, and enforces dialogue_mode = none
        let song = Song(id: "trk-1", title: "花鳥風月", artist: "SEKAI NO OWARI", album: "ENTERTAINMENT", albumId: "alb-7")
        let payload = MusicHTTP.makeStoryCreatePayload(
            song: song,
            orientation: "portrait",
            narrativeMode: .film,
            styleKey: "",
            stylePool: ["film", "cel90s"],
            subject: "cast",
            cast: ["kessoku": nil],
            outfit: "original",
            sceneCount: 6
        )
        XCTAssertEqual(payload["album_id"] as? String, "alb-7")
        XCTAssertEqual(payload["dialogue_mode"] as? String, "none")
        XCTAssertEqual(payload["subject"] as? String, "cast")
        XCTAssertEqual(payload["style_pool"] as? [String], ["film", "cel90s"])
        XCTAssertEqual(payload["outfit"] as? String, "original")
        XCTAssertNil(payload["style_key"])
        let encodedCast = payload["cast"] as? [String: Any]
        XCTAssertTrue(encodedCast?["kessoku"] is NSNull)

        // 4) Batch draw payload passes style_pool separately from styles=["limited"] and forwards explicit outfit
        let batchPayload = MusicHTTP.makeSongArtBatchPayload(
            song: song,
            subjects: ["cast"],
            styles: ["limited"],
            stylePool: ["film", "bonnard", "editorial", "cel90s"],
            outfit: "original",
            count: 3
        )
        XCTAssertEqual(batchPayload["styles"] as? [String], ["limited"])
        XCTAssertEqual(batchPayload["style_pool"] as? [String], ["film", "bonnard", "editorial", "cel90s"])
        XCTAssertEqual(batchPayload["outfit"] as? String, "original")
        XCTAssertEqual(batchPayload["count"] as? Int, 3)

        // 5) SongArtSettingsResponse decodes default_outfit, story_mode, story_scenes & merge preserves castCatalog
        let raw = Data("""
        {
            "subject": "cast",
            "style": "limited",
            "style_fixed": "film",
            "style_pool": ["film", "pencil"],
            "default_outfit": "casual",
            "story_mode": "montage",
            "story_scenes": 4
        }
        """.utf8)
        let decoded = try JSONDecoder().decode(SongArtSettingsResponse.self, from: raw)
        XCTAssertEqual(decoded.defaultOutfit, "casual")
        XCTAssertEqual(decoded.storyMode, "montage")
        XCTAssertEqual(decoded.storyScenes, 4)

        let prevWithCatalog = SongArtSettingsResponse(
            subject: "song",
            favoriteStyles: ["film", "bonnard"],
            castCatalog: SongArtCastCatalog(groups: [
                SongArtCastGroup(label: "乐队", units: [SongArtCastOption(key: "kessoku", label: "结束乐队")])
            ])
        )
        let merged = YinqiStore.mergedSongArtSettings(decoded, preserving: prevWithCatalog)
        XCTAssertEqual(merged.castCatalog?.allUnits.first?.key, "kessoku")
        XCTAssertEqual(merged.favoriteStyles, ["film", "bonnard"])
        XCTAssertEqual(merged.defaultOutfit, "casual")
    }

    // MARK: - 2026-12-17 Deep Audit & Fix Regression Tests

    func testLoudnessNormalizationPathsConvergeAtMinus14LUFSWithoutOnlineBlasts() throws {
        // ReplayGain -18 LUFS reference aligned by +4 dB -> -14 LUFS target.
        let rgMasterMinus10 = Song(id: "rg1", title: "Pop", artist: "A", album: "Al", trackGain: -8.0, trackPeak: 0.98)
        let rgGain = try XCTUnwrap(LoudnessNormalizer.linearGain(song: rgMasterMinus10, preferAlbumGain: false))

        let analyzedMasterMinus10 = AudioTrackIntelligence(
            songID: "an1", integratedLUFS: -10.0, peakDB: -0.6, bpm: nil, beatSeconds: [], outroStartSeconds: nil
        )
        let analyzedGain = try XCTUnwrap(analyzedMasterMinus10.normalizationGain)
        XCTAssertEqual(rgGain, analyzedGain, accuracy: 0.002, "ReplayGain and analyzed LUFS must converge identically")

        let untaggedOnline = Song(id: "online:youtube:abc123", title: "Online Track", artist: "B", album: "Single")
        let onlineGain = try XCTUnwrap(LoudnessNormalizer.linearGain(song: untaggedOnline, preferAlbumGain: false))
        XCTAssertLessThan(onlineGain, 0.80, "Untagged online track must be gently attenuated to avoid ear blasts")
        XCTAssertGreaterThan(onlineGain, 0.55)

        let untaggedLibrary = Song(id: "lib-untagged", title: "Unscanned FLAC", artist: "C", album: "Album")
        let libFallbackGain = try XCTUnwrap(LoudnessNormalizer.linearGain(song: untaggedLibrary, preferAlbumGain: false))
        XCTAssertLessThan(libFallbackGain, 0.90)
        // Analyzed fallback overrides untagged fallback once MusicUnderstanding finishes.
        let withAnalysis = try XCTUnwrap(LoudnessNormalizer.linearGain(
            song: untaggedLibrary, preferAlbumGain: false, analyzedFallbackLinear: analyzedGain
        ))
        XCTAssertEqual(withAnalysis, analyzedGain, accuracy: 0.001)
    }

    func testProxyBackpressureGateSuspendsAtHighWatermarkAndResumesAtLowWatermark() {
        var gate = ProxyBackpressureGate(highWatermarkBytes: 1_000, lowWatermarkBytes: 250)
        XCTAssertFalse(gate.isSuspended)

        XCTAssertFalse(gate.enqueue(bytes: 600))
        XCTAssertFalse(gate.isSuspended)

        XCTAssertTrue(gate.enqueue(bytes: 500), "Crossing high watermark (1100 >= 1000) must suspend upstream")
        XCTAssertTrue(gate.isSuspended)

        XCTAssertFalse(gate.enqueue(bytes: 200), "Already suspended: must not double-suspend")
        XCTAssertEqual(gate.inFlightBytes, 1_300)

        XCTAssertFalse(gate.complete(bytes: 800), "Still 500 bytes in flight (> 250 low watermark): stay suspended")
        XCTAssertTrue(gate.isSuspended)

        XCTAssertTrue(gate.complete(bytes: 300), "Dropping to 200 <= 250 low watermark must resume upstream")
        XCTAssertFalse(gate.isSuspended)
        XCTAssertEqual(gate.inFlightBytes, 200)

        gate.reset()
        XCTAssertEqual(gate.inFlightBytes, 0)
        XCTAssertFalse(gate.isSuspended)
    }

    func testLocalAudioCacheProxyRecoversListenerDropAndRebindsURLPreservingPartCache() async throws {
        let dir = FileManager.default.temporaryDirectory.appending(component: "YinqiProxyRecover-\(UUID().uuidString)")
        defer { try? FileManager.default.removeItem(at: dir) }

        let proxy = LocalAudioCacheProxy(partsDirectory: dir)
        defer { proxy.stop() }
        let initialPort = await proxy.ensureStarted(timeoutSeconds: 2.0)
        XCTAssertGreaterThan(initialPort, 0)
        XCTAssertTrue(proxy.isAlive)

        let song = Song(id: "rec-1", title: "Recover", artist: "A", album: "Al", suffix: "flac")
        let upstream = StreamTarget(
            url: URL(string: "http://127.0.0.1:59999/test.flac")!,
            source: .direct, variant: .original, profile: .ios, resolutionMS: 1, mimeType: "audio/flac"
        )
        let proxied = try XCTUnwrap(proxy.proxyTarget(for: song, upstream: upstream, onCommit: nil))
        XCTAssertFalse(proxy.needsRebind(url: proxied.url))

        // Seed cached bytes into the part entry before OS kills the listener in background.
        let entry = try XCTUnwrap(proxy.streamEntry(forSongID: song.id))
        let payload = Data((0..<4096).map { UInt8($0 & 0xFF) })
        entry.updateMetadata(totalLength: Int64(payload.count), contentType: "audio/flac")
        entry.writeChunk(payload, at: 0)

        // Simulate iOS reclaiming the NWListener socket during background suspension.
        proxy.simulateListenerDropForTesting()
        XCTAssertFalse(proxy.isAlive)
        XCTAssertTrue(proxy.needsRebind(url: proxied.url))

        // Restart listener and verify URL rebinds cleanly to new port and serves cached bytes from disk!
        let newPort = await proxy.ensureStarted(timeoutSeconds: 2.0)
        XCTAssertGreaterThan(newPort, 0)
        XCTAssertTrue(proxy.isAlive)
        let reboundURL = try XCTUnwrap(proxy.rebindURLIfNeeded(proxied.url))
        XCTAssertEqual(reboundURL.port, Int(newPort))
        XCTAssertFalse(proxy.needsRebind(url: reboundURL))

        let (served, resp) = try await URLSession.shared.data(from: reboundURL)
        XCTAssertEqual((resp as? HTTPURLResponse)?.statusCode, 200)
        XCTAssertEqual(served, payload)
    }

    func testPlaylistCreatePlanDeduplicatesLibraryAndOnlineAndReportsHonestPrompt() {
        let s1 = Song(id: "lib-1", title: "One", artist: "A", album: "Al")
        let s2 = Song(id: "lib-2", title: "Two", artist: "A", album: "Al")
        let onlineInLib = Song(id: "online:netease:1", title: "One Online", artist: "A", album: "Al", libraryId: "lib-1")
        let onlineNew = Song(id: "online:netease:2", title: "Online Fresh", artist: "B", album: "Single")
        let plan = PlaylistCreatePlan.make(from: [s1, s2, s1, onlineInLib, onlineNew, onlineNew])

        XCTAssertEqual(plan.directIDs, ["lib-1", "lib-2"])
        XCTAssertEqual(plan.onlineToIngest.map(\.id), ["online:netease:2"])
        XCTAssertEqual(plan.uniqueRequestedCount, 3)
        XCTAssertEqual(plan.deduplicatedCount, 3)

        let prompt = plan.savePromptMessage()
        XCTAssertTrue(prompt.contains("3 首"))
        XCTAssertTrue(prompt.contains("合并 3 首重复项"))
        XCTAssertTrue(prompt.contains("1 首在线曲目"))
        XCTAssertFalse(prompt.contains("含已播和重复项"))

        let report = PlaylistCreateReport(
            playlist: Playlist(id: "p1", name: "测试", songCount: 2, duration: nil, coverArt: nil, comment: nil, songIds: nil),
            requestedSongCount: 3,
            confirmedAddedCount: 2,
            queuedOnlineCount: 1,
            failedItems: [PlaylistSongWriteFailure(songID: "batch", title: "2 首", reason: "err", count: 2)],
            catalogSynced: true,
            deduplicatedCount: 3
        )
        let feedback = report.feedbackMessage()
        XCTAssertTrue(feedback.contains("合并 3 首重复"))
        XCTAssertTrue(feedback.contains("2 首未加入"), "Batch failure must report total failed song count, not item count")
    }

    func testLibraryDatabaseIncrementalPlaylistUpdatesAndBatchQueries() async throws {
        let db = try LibraryDatabase()
        let songs = [
            Song(id: "s1", title: "Alpha", artist: "Art", album: "Alb", coverArt: "c1"),
            Song(id: "s2", title: "Beta", artist: "Art", album: "Alb", coverArt: "c2"),
            Song(id: "s3", title: "Gamma", artist: "Art", album: "Alb", coverArt: "c3")
        ]
        let pl = Playlist(id: "pl1", name: "初始歌单", songCount: 2, duration: nil, coverArt: nil, comment: nil, songIds: ["s1", "s2"])
        try db.replaceCatalog(CatalogSnapshot(version: "v1", songs: songs, albums: [], artists: [], playlists: [pl]))

        // Incremental add, move, remove, rename, delete without full catalog replacement.
        _ = db.addPlaylistTracksLocal(playlistID: "pl1", songIDs: ["s3"])
        XCTAssertEqual(db.playlistEntries("pl1").map(\.song.id), ["s1", "s2", "s3"])

        _ = db.movePlaylistTrackLocal(playlistID: "pl1", from: 0, to: 2)
        XCTAssertEqual(db.playlistEntries("pl1").map(\.song.id), ["s2", "s3", "s1"])

        _ = db.removePlaylistTrackLocal(playlistID: "pl1", index: 1)
        XCTAssertEqual(db.playlistEntries("pl1").map(\.song.id), ["s2", "s1"])

        let renamed = try XCTUnwrap(db.renamePlaylistLocal(id: "pl1", name: "新名字"))
        XCTAssertEqual(renamed.playlists.first(where: { $0.id == "pl1" })?.name, "新名字")

        let asyncEntries = await db.playlistEntriesAsync("pl1")
        XCTAssertEqual(asyncEntries.map(\.song.id), ["s2", "s1"])

        let batchMap = await db.songsAsync(ids: ["s1", "s3", "missing"])
        XCTAssertEqual(Set(batchMap.keys), ["s1", "s3"])

        let all = await db.allSongsAsync()
        XCTAssertEqual(all.count, 3)

        let deleted = try XCTUnwrap(db.deletePlaylistLocal(id: "pl1"))
        XCTAssertTrue(deleted.playlists.isEmpty)
        XCTAssertTrue(db.playlistEntries("pl1").isEmpty)
    }

    #if os(macOS)
    @MainActor
    func testMacKeyboardShortcutPolicyProtectsTextInputsSheetsAndCommandPalette() {
        let textView = NSTextView()
        let textField = NSTextField()
        let searchField = NSSearchField()
        let plainView = NSView()

        // Text inputs MUST block bare Space playback toggle.
        XCTAssertTrue(MacKeyboardShortcutPolicy.isTextInputResponder(textView))
        XCTAssertTrue(MacKeyboardShortcutPolicy.isTextInputResponder(textField))
        XCTAssertTrue(MacKeyboardShortcutPolicy.isTextInputResponder(searchField))
        XCTAssertFalse(MacKeyboardShortcutPolicy.isTextInputResponder(plainView))

        XCTAssertFalse(MacKeyboardShortcutPolicy.shouldTogglePlaybackOnBareSpace(
            keyCode: 49, modifiers: [], isRepeat: false, hasAttachedSheet: false,
            showsCommandPalette: false, hasActiveTrack: true, firstResponder: textView
        ))
        XCTAssertFalse(MacKeyboardShortcutPolicy.shouldTogglePlaybackOnBareSpace(
            keyCode: 49, modifiers: [], isRepeat: false, hasAttachedSheet: false,
            showsCommandPalette: false, hasActiveTrack: true, firstResponder: searchField
        ))
        // Sheets, command palette, repeat keys, modifiers, and empty player MUST also block bare Space.
        XCTAssertFalse(MacKeyboardShortcutPolicy.shouldTogglePlaybackOnBareSpace(
            keyCode: 49, modifiers: [], isRepeat: false, hasAttachedSheet: true,
            showsCommandPalette: false, hasActiveTrack: true, firstResponder: plainView
        ))
        XCTAssertFalse(MacKeyboardShortcutPolicy.shouldTogglePlaybackOnBareSpace(
            keyCode: 49, modifiers: [], isRepeat: false, hasAttachedSheet: false,
            showsCommandPalette: true, hasActiveTrack: true, firstResponder: plainView
        ))
        XCTAssertFalse(MacKeyboardShortcutPolicy.shouldTogglePlaybackOnBareSpace(
            keyCode: 49, modifiers: [], isRepeat: true, hasAttachedSheet: false,
            showsCommandPalette: false, hasActiveTrack: true, firstResponder: plainView
        ))
        XCTAssertFalse(MacKeyboardShortcutPolicy.shouldTogglePlaybackOnBareSpace(
            keyCode: 49, modifiers: [.command], isRepeat: false, hasAttachedSheet: false,
            showsCommandPalette: false, hasActiveTrack: true, firstResponder: plainView
        ))
        // Normal browsing / stage view with active track MUST allow bare Space.
        XCTAssertTrue(MacKeyboardShortcutPolicy.shouldTogglePlaybackOnBareSpace(
            keyCode: 49, modifiers: [], isRepeat: false, hasAttachedSheet: false,
            showsCommandPalette: false, hasActiveTrack: true, firstResponder: plainView
        ))
    }

    func testMacDesktopLyricsMultiMonitorOriginPreservationAndDisconnectFallback() {
        let primary = NSRect(x: 0, y: 0, width: 1512, height: 944)
        let secondary = NSRect(x: 1512, y: 0, width: 2560, height: 1415)
        let size = NSSize(width: 720, height: 126)

        // Saved coordinate on secondary display MUST remain on secondary display (not yanked back to primary).
        let onSecondary = NSPoint(x: 2000, y: 120)
        let restored = MacDesktopLyricsController.resolveOrigin(
            savedOrigin: onSecondary,
            panelSize: size,
            screenVisibleFrames: [primary, secondary],
            primaryVisibleFrame: primary
        )
        XCTAssertEqual(restored.x, 2000, accuracy: 0.5)
        XCTAssertEqual(restored.y, 120, accuracy: 0.5)

        // When secondary display is unplugged, panel MUST safely fall back onto primary display.
        let recovered = MacDesktopLyricsController.resolveOrigin(
            savedOrigin: onSecondary,
            panelSize: size,
            screenVisibleFrames: [primary],
            primaryVisibleFrame: primary
        )
        XCTAssertTrue(primary.contains(NSPoint(x: recovered.x + size.width / 2, y: recovered.y + size.height / 2)))
    }

    @MainActor
    func testMacPlayerAudioOutputDeviceUIDAndHardwareMetrics() {
        let metrics = MusicPlayer.macCurrentAudioOutputMetrics(preferredUID: nil)
        XCTAssertGreaterThan(metrics.sampleRate, 0)
        XCTAssertFalse(metrics.outputPorts.isEmpty)

        let dir = FileManager.default.temporaryDirectory.appending(component: UUID().uuidString)
        let player = MusicPlayer(
            storage: PlaybackStorage(defaults: UserDefaults(suiteName: "MacAudioUID.\(UUID().uuidString)")!),
            log: ProbeLog(directory: dir, diskWritesEnabled: false),
            integrateWithSystem: false,
            resolve: { _, _ in throw PlaybackError.offlineUnavailable },
            cover: { _ in nil },
            onUnauthorized: {}
        )
        player.setAudioOutputDeviceUID("test-dac-uid")
        XCTAssertEqual(player.preferredAudioOutputDeviceUID, "test-dac-uid")
        XCTAssertEqual(player.avPlayer.audioOutputDeviceUniqueID, "test-dac-uid")
        player.setAudioOutputDeviceUID(nil)
        XCTAssertNil(player.preferredAudioOutputDeviceUID)
    }

    @MainActor
    func testMacShortcutChordMatchingImeResilienceAndStoreCustomization() {
        // 1. Canonical chord matching & CJK IME physical keyCode resilience
        XCTAssertTrue(MacShortcutChord.matches(chord: "[", keyCode: 33, characters: "[", charactersIgnoringModifiers: "[", modifiers: []))
        XCTAssertTrue(MacShortcutChord.matches(chord: "[", keyCode: 33, characters: "「", charactersIgnoringModifiers: "「", modifiers: []))
        XCTAssertTrue(MacShortcutChord.matches(chord: "]", keyCode: 30, characters: "」", charactersIgnoringModifiers: "」", modifiers: []))
        XCTAssertTrue(MacShortcutChord.matches(chord: ",", keyCode: 43, characters: "，", charactersIgnoringModifiers: "，", modifiers: []))
        XCTAssertTrue(MacShortcutChord.matches(chord: ".", keyCode: 47, characters: "。", charactersIgnoringModifiers: "。", modifiers: []))
        XCTAssertTrue(MacShortcutChord.matches(chord: "/", keyCode: 44, characters: "、", charactersIgnoringModifiers: "、", modifiers: []))
        // `?` (Shift+/) MUST match "?" and MUST NOT match "/"
        XCTAssertTrue(MacShortcutChord.matches(chord: "?", keyCode: 44, characters: "?", charactersIgnoringModifiers: "/", modifiers: [.shift]))
        XCTAssertTrue(MacShortcutChord.matches(chord: "?", keyCode: 44, characters: "？", charactersIgnoringModifiers: "？", modifiers: [.shift]))
        XCTAssertFalse(MacShortcutChord.matches(chord: "/", keyCode: 44, characters: "?", charactersIgnoringModifiers: "/", modifiers: [.shift]))
        // Strict modifier check for ⌘⇧F vs ⌘F
        XCTAssertTrue(MacShortcutChord.matches(chord: "mod+shift+f", keyCode: 3, characters: "F", charactersIgnoringModifiers: "F", modifiers: [.command, .shift]))
        XCTAssertFalse(MacShortcutChord.matches(chord: "mod+shift+f", keyCode: 3, characters: "f", charactersIgnoringModifiers: "f", modifiers: [.command]))
        // Capture rules: Escape cancels, pure Option blocked, Command+Shift allowed
        XCTAssertNil(MacShortcutChord.captureChord(keyCode: 53, characters: "\u{1b}", charactersIgnoringModifiers: "\u{1b}", modifiers: []))
        XCTAssertNil(MacShortcutChord.captureChord(keyCode: 0, characters: "å", charactersIgnoringModifiers: "a", modifiers: [.option]))
        XCTAssertEqual(MacShortcutChord.captureChord(keyCode: 3, characters: "F", charactersIgnoringModifiers: "F", modifiers: [.command, .shift]), "mod+shift+f")
        XCTAssertEqual(MacShortcutChord.displayLabel(for: "mod+shift+f"), "⇧⌘F")
        XCTAssertEqual(MacShortcutChord.displayLabel(for: " "), "空格")
        XCTAssertEqual(MacShortcutChord.displayLabel(for: "Escape"), "Esc")

        // 2. Store defaults match Hakoniwa music shortcuts 1:1, persist rebinds & enforce conflicts
        let suite = "MacShortcutStoreTests.\(UUID().uuidString)"
        let defaults = UserDefaults(suiteName: suite)!
        defer { defaults.removePersistentDomain(forName: suite) }

        let store = MacShortcutStore(defaults: defaults)
        XCTAssertEqual(store.chord(for: .musicPlay), " ")
        XCTAssertEqual(store.chord(for: .musicSeekBack), "[")
        XCTAssertEqual(store.chord(for: .musicSeekFwd), "]")
        XCTAssertEqual(store.chord(for: .musicLyrics), "l")
        XCTAssertEqual(store.chord(for: .musicQueue), "q")
        XCTAssertEqual(store.chord(for: .musicToggleSub), "t")
        XCTAssertEqual(store.chord(for: .musicArtPrev), ",")
        XCTAssertEqual(store.chord(for: .musicArtNext), ".")
        XCTAssertEqual(store.chord(for: .musicStageLayout), "v")
        XCTAssertEqual(store.chord(for: .musicZen), "h")
        XCTAssertEqual(store.chord(for: .musicLyricSide), "s")
        XCTAssertEqual(store.chord(for: .globalSearch), "/")
        XCTAssertEqual(store.chord(for: .globalBack), "Escape")
        XCTAssertEqual(store.chord(for: .globalFullscreen), "mod+shift+f")
        XCTAssertEqual(store.chord(for: .globalShortcutsHelp), "?")
        XCTAssertEqual(store.chord(for: .navListen), "1")
        XCTAssertEqual(store.chord(for: .navGallery), "9")

        // Conflict with another action & reserved menu chord MUST fail
        if case .success = store.setChord("q", for: .musicLyrics) {
            XCTFail("Rebinding lyrics to occupied 'q' should fail")
        }
        if case .success = store.setChord("mod+k", for: .globalSearch) {
            XCTFail("Rebinding to reserved menu shortcut ⌘K should fail")
        }

        // Valid rebind persists across fresh store instance
        if case .failure(let err) = store.setChord("b", for: .musicQueue) {
            XCTFail("Expected valid rebind to succeed, got: \(err)")
        }
        XCTAssertTrue(store.isModified(.musicQueue))
        let reloaded = MacShortcutStore(defaults: defaults)
        XCTAssertEqual(reloaded.chord(for: .musicQueue), "b")

        // Clearing & resetting all restores defaults
        reloaded.clear(.musicLyrics)
        XCTAssertEqual(reloaded.chord(for: .musicLyrics), "")
        reloaded.resetAll()
        XCTAssertEqual(reloaded.chord(for: .musicQueue), "q")
        XCTAssertEqual(reloaded.chord(for: .musicLyrics), "l")
    }

    func testSongArtVisualPresetParamsPreservesRefModeAndBasedOnAcrossSync() throws {
        let json = """
        {
          "ok": true,
          "state": {
            "active_id": "custom_draft",
            "based_on": "u_night01",
            "draft": {
              "outfit": "lounge",
              "socks": "barefoot",
              "shoes": "barefoot",
              "proportion": "balanced_60",
              "framing": "seated_full",
              "angle": "high_angle",
              "focus": "feet_shoes",
              "ref_mode": "none"
            },
            "custom": [
              {
                "id": "u_night01",
                "name": "居家赤足",
                "builtin": false,
                "params": {
                  "outfit": "lounge",
                  "socks": "barefoot",
                  "shoes": "barefoot",
                  "ref_mode": "high"
                }
              }
            ]
          },
          "effective_params": {
            "outfit": "lounge",
            "socks": "barefoot",
            "shoes": "barefoot",
            "proportion": "balanced_60",
            "framing": "seated_full",
            "angle": "high_angle",
            "focus": "feet_shoes",
            "ref_mode": "none"
          },
          "effective_note": "低马尾",
          "active_name": "自定义",
          "summary": "居家睡裙 · 不穿袜 · 不挂参考图"
        }
        """
        let decoded = try JSONDecoder().decode(SongArtVisualPresetsResponse.self, from: Data(json.utf8))
        XCTAssertEqual(decoded.state.basedOn, "u_night01")
        XCTAssertEqual(decoded.effectiveParams.refMode, "none")
        XCTAssertEqual(decoded.effectiveParams.value(for: "ref_mode"), "none")
        XCTAssertEqual(decoded.state.custom.first?.params.refMode, "high")
        XCTAssertEqual(decoded.effectiveParams.toPayload()["ref_mode"], "none")
        XCTAssertTrue(decoded.catalog.contains(where: { $0.key == "ref_mode" }))

        var mutated = SongArtVisualPresetParams.allAuto
        XCTAssertTrue(mutated.isAllAuto)
        mutated.setValue("high", for: "ref_mode")
        XCTAssertFalse(mutated.isAllAuto)
        XCTAssertEqual(mutated.toPayload()["ref_mode"], "high")
        XCTAssertEqual(
            SongArtVisualPresetsResponse.summaryFor(params: mutated),
            "全身强还原"
        )
    }
    #endif

    #if os(iOS)
    func testScrubProgressBarRelativeAndFineVerticalScrubbing() {
        // Normal 1x scrubbing from 60s across +100pt on a 200pt track of a 200s song -> 160s.
        let normal = ScrubProgressBar.scrubTargetTime(
            anchorTime: 60, translationX: 100, translationY: 10, trackWidth: 200, duration: 200
        )
        XCTAssertEqual(normal, 160, accuracy: 0.01)

        // Vertical offset 60pt -> half-speed (0.5x) fine scrubbing -> 60 + 50 = 110s.
        let halfSpeed = ScrubProgressBar.scrubTargetTime(
            anchorTime: 60, translationX: 100, translationY: 60, trackWidth: 200, duration: 200
        )
        XCTAssertEqual(halfSpeed, 110, accuracy: 0.01)

        // Vertical offset 120pt -> quarter-speed (0.25x) ultra-fine scrubbing -> 60 + 25 = 85s.
        let quarterSpeed = ScrubProgressBar.scrubTargetTime(
            anchorTime: 60, translationX: 100, translationY: -120, trackWidth: 200, duration: 200
        )
        XCTAssertEqual(quarterSpeed, 85, accuracy: 0.01)

        // Clamps cleanly at [0, duration].
        XCTAssertEqual(
            ScrubProgressBar.scrubTargetTime(anchorTime: 10, translationX: -500, translationY: 0, trackWidth: 200, duration: 200),
            0, accuracy: 0.01
        )
        XCTAssertEqual(
            ScrubProgressBar.scrubTargetTime(anchorTime: 190, translationX: 500, translationY: 0, trackWidth: 200, duration: 200),
            200, accuracy: 0.01
        )
    }

    func testLiveActivityCoverVersioningRejectsZeroAndSeparatesVersions() {
        XCTAssertNil(YinqiLiveActivityConstants.sharedCoverURL(version: 0))
        XCTAssertNil(YinqiLiveActivityConstants.loadSharedCoverImage(version: 0))
        if let v1 = YinqiLiveActivityConstants.sharedCoverURL(version: 1),
           let v2 = YinqiLiveActivityConstants.sharedCoverURL(version: 2) {
            XCTAssertNotEqual(v1.lastPathComponent, v2.lastPathComponent)
            XCTAssertTrue(v1.lastPathComponent.contains("_v1.jpg"))
            XCTAssertTrue(v2.lastPathComponent.contains("_v2.jpg"))
        }
    }
    #endif
}
