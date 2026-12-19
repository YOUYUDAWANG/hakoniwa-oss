import XCTest
@testable import CinemaIOS

@MainActor
final class CinemaIOSTests: XCTestCase {
    func testTouchGestureEdgeExclusionsIgnoreControlCenterAndHomeBar() {
        var machine = CinemaTouchGestureStateMachine()
        let viewport = CGSize(width: 852, height: 393)

        // 顶部 44pt 控制中心区
        machine.begin(at: CGPoint(x: 200, y: 20), viewport: viewport, brightness: 0.5, volume: 0.5, position: 100, duration: 1800)
        XCTAssertEqual(machine.axis, .ignored)
        XCTAssertEqual(machine.update(to: CGPoint(x: 200, y: 120), viewport: viewport), .none)

        // 底部 36pt Home 条区
        machine.begin(at: CGPoint(x: 600, y: 370), viewport: viewport, brightness: 0.5, volume: 0.5, position: 100, duration: 1800)
        XCTAssertEqual(machine.axis, .ignored)
        XCTAssertEqual(machine.update(to: CGPoint(x: 600, y: 260), viewport: viewport), .none)
    }

    func testTouchGestureDirectionLockBrightnessVolumeAndSeek() {
        var machine = CinemaTouchGestureStateMachine()
        let viewport = CGSize(width: 800, height: 400)

        // 左半屏上滑 -> 调亮且夹紧在 0...1
        machine.begin(at: CGPoint(x: 180, y: 220), viewport: viewport, brightness: 0.5, volume: 0.5, position: 300, duration: 1800)
        let bRes = machine.update(to: CGPoint(x: 182, y: 100), viewport: viewport)
        XCTAssertEqual(machine.axis, .brightness)
        if case let .brightness(val) = bRes {
            XCTAssertEqual(val, 1.0, accuracy: 0.01)
        } else {
            XCTFail("Expected brightness update")
        }

        // 右半屏下滑 -> 调小音量
        machine.reset()
        machine.begin(at: CGPoint(x: 620, y: 160), viewport: viewport, brightness: 0.5, volume: 0.6, position: 300, duration: 1800)
        let vRes = machine.update(to: CGPoint(x: 622, y: 280), viewport: viewport)
        XCTAssertEqual(machine.axis, .volume)
        if case let .volume(val) = vRes {
            XCTAssertEqual(val, 0.1, accuracy: 0.02)
        } else {
            XCTFail("Expected volume update")
        }

        // 横滑 -> 锁定进度拖动，且随后轻微纵向偏移绝不跳去调亮度/音量
        machine.reset()
        machine.begin(at: CGPoint(x: 300, y: 200), viewport: viewport, brightness: 0.5, volume: 0.5, position: 300, duration: 1800)
        let sRes = machine.update(to: CGPoint(x: 500, y: 205), viewport: viewport)
        XCTAssertEqual(machine.axis, .horizontal)
        if case let .seek(target, delta) = sRes {
            XCTAssertGreaterThan(delta, 10)
            XCTAssertEqual(target, 300 + delta, accuracy: 0.01)
        } else {
            XCTFail("Expected horizontal seek update")
        }
        let sRes2 = machine.update(to: CGPoint(x: 520, y: 310), viewport: viewport)
        XCTAssertEqual(machine.axis, .horizontal)
        if case .seek = sRes2 { } else { XCTFail("Must stay locked on horizontal seek") }
    }

    func testPlaybackCompletionThresholdAndSharedStoreBehavior() async throws {
        XCTAssertFalse(CinemaIOSPlaybackCoordinator.isCompleted(seconds: 40, duration: 50))
        XCTAssertFalse(CinemaIOSPlaybackCoordinator.isCompleted(seconds: 1000, duration: 1500))
        XCTAssertTrue(CinemaIOSPlaybackCoordinator.isCompleted(seconds: 1390, duration: 1500))
        XCTAssertTrue(CinemaIOSPlaybackCoordinator.isCompleted(seconds: 1460, duration: 1500))

        let store = CinemaStore(loadAccount: false)
        let lib = CinemaLibraryView(id: "anime", name: "动画", kind: "tvshows")
        store.selectSection(.library(lib))
        store.selectSection(.discover)
        XCTAssertEqual(store.lastLibrarySection, .library(lib))

        let disc = CinemaDiscovery()
        disc.receipts["movie/10/0"] = ExploreReceipt(ok: false, status: "unconfirmed", message: "未确认")
        disc.clearUnconfirmedReceipt(for: "movie/10/0")
        XCTAssertNil(disc.receipts["movie/10/0"])
    }

    func testSharedNijikaDeepLinkAndDanmakuUtilities() {
        let actions = CinemaDeepLinkAction.extract(from: "去看吧 [▶ 直接播放《千与千寻》](hkcinema://play/42)")
        XCTAssertEqual(actions.count, 1)
        XCTAssertEqual(actions.first?.label, "直接播放《千与千寻》")
        XCTAssertEqual(actions.first?.isPlay, true)

        let filter = CinemaDanmakuFilter(rules: ["剧透", "/^刷屏+$/"])
        XCTAssertTrue(filter.isBlocked("前方高能剧透"))
        XCTAssertTrue(filter.isBlocked("刷屏屏"))
        XCTAssertFalse(filter.isBlocked("名场面"))

        XCTAssertTrue(CinemaStore.isDirectMediaLink("magnet:?xt=urn:btih:0123456789abcdef0123456789abcdef01234567"))
        XCTAssertTrue(CinemaStore.isDirectMediaLink("https://115cdn.com/s/sw3abc"))
        XCTAssertFalse(CinemaStore.isDirectMediaLink("葬送的芙莉莲"))
    }

    func testTouchGestureLongPressLocksOutDragAndActiveDragRejectsLongPress() {
        var machine = CinemaTouchGestureStateMachine()
        let viewport = CGSize(width: 852, height: 393)

        // 1) 长按 2.5× 激活后，任意拖动（亮度/音量/进度）都必须被锁死
        XCTAssertTrue(machine.beginLongPressBoost())
        XCTAssertEqual(machine.axis, .longPressBoost)

        machine.begin(at: CGPoint(x: 160, y: 200), viewport: viewport, brightness: 0.5, volume: 0.5, position: 200, duration: 1800)
        XCTAssertEqual(machine.axis, .longPressBoost)
        XCTAssertEqual(machine.update(to: CGPoint(x: 160, y: 80), viewport: viewport), .none)
        XCTAssertEqual(machine.update(to: CGPoint(x: 420, y: 200), viewport: viewport), .none)

        // drag 结束时的 resetDrag 不得解除仍在按住的长按态
        machine.resetDrag()
        XCTAssertEqual(machine.axis, .longPressBoost)

        // 松开长按后恢复 .none，可重新响应拖动
        XCTAssertTrue(machine.endLongPressBoost())
        XCTAssertEqual(machine.axis, .none)

        // 2) 已经进入横向进度拖动后，长按加速必须被拒绝，防止手停顿时误触发 2.5×
        machine.begin(at: CGPoint(x: 300, y: 200), viewport: viewport, brightness: 0.5, volume: 0.5, position: 200, duration: 1800)
        _ = machine.update(to: CGPoint(x: 360, y: 202), viewport: viewport)
        XCTAssertEqual(machine.axis, .horizontal)
        XCTAssertFalse(machine.beginLongPressBoost())
        XCTAssertEqual(machine.axis, .horizontal)
    }

    func testSameOriginProxyStreamAuthHeadersNeverLeakToThirdPartyCDN() throws {
        let sessionClient = try CinemaClient(server: "https://hakoniwa.example.com", key: "", sessionToken: "ios_sess_999")
        let sameOrigin = sessionClient.mpvAuthHeaderFields(for: "https://hakoniwa.example.com/api/cinema/stream/88/src1")
        XCTAssertNotNil(sameOrigin)
        XCTAssertTrue(sameOrigin?.contains("Cookie: hk_session=ios_sess_999") == true)
        XCTAssertTrue(sameOrigin?.contains("Origin: https://hakoniwa.example.com") == true)

        let keyClient = try CinemaClient(server: "https://hakoniwa.example.com", key: "ios_key_abc", sessionToken: nil)
        let sameOriginKey = keyClient.mpvAuthHeaderFields(for: "https://hakoniwa.example.com/api/cinema/stream/88/src1")
        XCTAssertTrue(sameOriginKey?.contains("Authorization: Bearer ios_key_abc") == true)

        let thirdParty = sessionClient.mpvAuthHeaderFields(for: "https://cdn.115cdn.net/video.mkv?pickcode=xyz")
        XCTAssertNil(thirdParty, "Third-party CDN URLs must never receive Hakoniwa session headers")
    }

    func testExploreSortOrdersAndTMDBQueryPathsKeepMissingScoresAndDatesLast() {
        let discovery = CinemaDiscovery()
        let shelf = ExploreShelf(filter: .init())
        shelf.items = [
            ExploreTitle(kind: .anime, id: 1, title: "未评分老番", date: "1998-04-03"),
            ExploreTitle(kind: .anime, id: 2, title: "高分新番", date: "2025-01-10", score: 9.2, votes: 8000),
            ExploreTitle(kind: .anime, id: 3, title: "无日期低分", date: "", score: 6.1, votes: 400),
            ExploreTitle(kind: .anime, id: 4, title: "中分中番", date: "2016-07-05", score: 8.3, votes: 4200),
        ]

        shelf.sortOrder = .ratingDesc
        XCTAssertEqual(shelf.displayedItems(using: discovery).map(\.id), [2, 4, 3, 1])

        shelf.sortOrder = .ratingAsc
        XCTAssertEqual(shelf.displayedItems(using: discovery).map(\.id), [3, 4, 2, 1])

        shelf.sortOrder = .dateDesc
        XCTAssertEqual(shelf.displayedItems(using: discovery).map(\.id), [2, 4, 1, 3])

        shelf.sortOrder = .dateAsc
        XCTAssertEqual(shelf.displayedItems(using: discovery).map(\.id), [1, 4, 2, 3])

        XCTAssertTrue(ExploreFilter(kind: .movie, sort: .hot).path(1, fresh: false).contains("sort=hot"))
        XCTAssertTrue(ExploreFilter(kind: .movie, sort: .ratingDesc).path(1, fresh: false).contains("sort=rated"))
        XCTAssertTrue(ExploreFilter(kind: .movie, sort: .ratingAsc).path(1, fresh: false).contains("sort=rating_asc"))
        XCTAssertTrue(ExploreFilter(kind: .tv, sort: .dateDesc).path(2, fresh: false).contains("sort=date_desc"))
        XCTAssertTrue(ExploreFilter(kind: .tv, sort: .dateAsc).path(1, fresh: false).contains("sort=date_asc"))
    }

    func testDanmakuPhysicsCollisionAndIntroDetection() {
        let lane = CinemaScrollLaneState(spawnTime: 0, width: 160, speedPtPerSec: 140)
        XCTAssertTrue(lane.willClash(now: 0.8, screenWidth: 852, safeGap: 40, nextSpeed: 140))
        XCTAssertFalse(lane.willClash(now: 2.0, screenWidth: 852, safeGap: 40, nextSpeed: 140))
        XCTAssertTrue(lane.willClash(now: 2.0, screenWidth: 852, safeGap: 40, nextSpeed: 260))

        var items: [CinemaDanmakuItem] = (0..<24).map { i in
            CinemaDanmakuItem(t: Double(i) * 45.0, m: 1, c: "#ffffff", s: "普通弹幕 \(i)")
        }
        items.append(CinemaDanmakuItem(t: 50, m: 1, c: "#ffffff", s: "空降 2:20"))
        items.append(CinemaDanmakuItem(t: 54, m: 1, c: "#ffffff", s: "跳伞 2:21"))
        items.append(CinemaDanmakuItem(t: 56, m: 1, c: "#ffffff", s: "指挥官 跳到 2:19"))

        let intro = CinemaDanmakuIntroDetector.detect(items: items, duration: 1440)
        XCTAssertNotNil(intro)
        XCTAssertEqual(intro?.end ?? 0, 140, accuracy: 2.0)
    }

    func testColdStartPendingDeepLinkConsumedAfterSessionRestore() async throws {
        let cfg = URLSessionConfiguration.ephemeral
        cfg.protocolClasses = [IOSColdStartStubProtocol.self]
        let stubSession = URLSession(configuration: cfg)
        let client = try CinemaClient(server: "https://ios-stub.cinema.test", key: "", sessionToken: "ios-tok", session: stubSession)

        let store = CinemaStore(loadAccount: false)
        store.client = client
        XCTAssertFalse(store.isSignedIn)

        store.handleDeepLink(URL(string: "hkcinema://item/ios-ep-99")!)
        XCTAssertTrue(store.detailStack.isEmpty)

        await store.restoreSessionIfPossible()
        XCTAssertTrue(store.isSignedIn)
        XCTAssertEqual(store.detailStack.last, "ios-ep-99")
    }

    func testDeepLinkRoutingHandlesSchemesAndDuplicateQueryKeys() {
        let store = CinemaStore(loadAccount: false)
        store.client = try? CinemaClient(server: "http://127.0.0.1:8000", key: "", sessionToken: nil)
        store.me = CinemaMe(kind: "owner", name: "tester", scopes: ["*"])

        store.handleDeepLink(URL(string: "hkcinema://discover")!)
        XCTAssertEqual(store.activeSection, .discover)

        store.handleDeepLink(URL(string: "hkcinema://schedule")!)
        XCTAssertEqual(store.activeSection, .schedule)

        store.handleDeepLink(URL(string: "hakoniwa://space/cinema?item=old&item=latest")!)
        XCTAssertEqual(store.detailStack.last, "latest")
    }

    func testSeriesPrefsDecodingAndCrossEpisodeVersionMatcher() throws {
        let json = """
        {
          "dm_source": "bili:12345",
          "dm_offset": -1.5,
          "dm_on": true,
          "audio_lang": "jpn",
          "sub_lang": "chi",
          "sec_sub_lang": "jpn",
          "anime4k": "a_fast",
          "ep_sub_offsets": {"ep1": 0.4, "ep2": -0.2}
        }
        """.data(using: .utf8)!
        let prefs = try CinemaJSON.decode(CinemaSeriesPrefsDTO.self, from: json)
        XCTAssertEqual(prefs.dmSource, "bili:12345")
        XCTAssertEqual(prefs.dmOffset ?? 0, -1.5, accuracy: 0.01)
        XCTAssertEqual(prefs.dmOn, true)
        XCTAssertEqual(prefs.audioLang, "jpn")
        XCTAssertEqual(prefs.subLang, "chi")
        XCTAssertEqual(prefs.secSubLang, "jpn")
        XCTAssertEqual(prefs.anime4k, "a_fast")
        XCTAssertEqual(prefs.epSubOffsets?["ep1"] ?? 0, 0.4, accuracy: 0.01)

        let versions = [
            CinemaVersionMeta(id: "v1", name: "ep03.1080p.web", label: "1080P WEB-DL 简中", sizeGb: 1.1, playable: true, selected: true, specs: nil),
            CinemaVersionMeta(id: "v2", name: "ep03.4k.dv.bdremux", label: "4K DV BDREMUX 双语", sizeGb: 7.8, playable: true, selected: false, specs: nil),
        ]
        let matched = CinemaVersionMatcher.bestMatch(versions: versions, preferredLabel: "4K DV BDREMUX 简中")
        XCTAssertEqual(matched?.id, "v2")
        XCTAssertNil(CinemaVersionMatcher.bestMatch(versions: versions, preferredLabel: "480P AVI 俄语"))
    }

    func testIntroMarkerBoundsAndChapterOpEdDetection() {
        XCTAssertNil(CinemaIOSPlaybackCoordinator.introRange(markingEndAt: 5))
        XCTAssertNil(CinemaIOSPlaybackCoordinator.introRange(markingEndAt: 650))
        XCTAssertNil(CinemaIOSPlaybackCoordinator.introRange(markingEndAt: .nan))

        let early = CinemaIOSPlaybackCoordinator.introRange(markingEndAt: 45)
        XCTAssertEqual(early?.start ?? -1, 0, accuracy: 0.01)
        XCTAssertEqual(early?.end ?? -1, 45, accuracy: 0.01)

        let standard = CinemaIOSPlaybackCoordinator.introRange(markingEndAt: 155)
        XCTAssertEqual(standard?.start ?? -1, 65, accuracy: 0.01)
        XCTAssertEqual(standard?.end ?? -1, 155, accuracy: 0.01)

        let chapters: [(title: String, time: Double)] = [
            ("Prologue", 0),
            ("OP", 60),
            ("Part A", 150),
            ("ED", 1320),
            ("Next", 1410),
        ]
        let detected = CinemaChapterOpEdDetector.detect(chapters: chapters, duration: 1440)
        XCTAssertNotNil(detected)
        XCTAssertEqual(detected?.start ?? -1, 60, accuracy: 0.1)
        XCTAssertEqual(detected?.end ?? -1, 150, accuracy: 0.1)
        XCTAssertEqual(detected?.outro ?? -1, 1320, accuracy: 0.1)
    }

    func testDiskCacheAccountingAndMalformedSeekIndexSafety() async throws {
        let dir = FileManager.default.temporaryDirectory.appending(path: "cinema-ios-cache-\(UUID().uuidString)")
        defer { try? FileManager.default.removeItem(at: dir) }
        try FileManager.default.createDirectory(at: dir, withIntermediateDirectories: true)

        // 写入一个损坏孤儿文件 + 两个合法分片（限额 12KB）
        let writer = CinemaDiskCache(root: dir, limit: 12 * 1024)
        writer.store(Data(repeating: 0x55, count: 6 * 1024), key: "ioskey", start: 0, total: 18 * 1024)
        writer.store(Data(repeating: 0x66, count: 6 * 1024), key: "ioskey", start: 6 * 1024, total: 18 * 1024)
        let initialBytes = await writer.currentBytesAsync()
        XCTAssertEqual(initialBytes, 12 * 1024)

        try Data(repeating: 0x99, count: 4096).write(to: dir.appending(path: "orphan.bin"))

        let cache = CinemaDiskCache(root: dir, limit: 12 * 1024)
        let counted = await cache.currentBytesAsync()
        XCTAssertEqual(counted, 12 * 1024)

        // currentBytesAsync 之后再写入新分片，必须触发 LRU 淘汰保持 <= limit
        cache.store(Data(repeating: 0x77, count: 6 * 1024), key: "ioskey", start: 12 * 1024, total: 18 * 1024)
        let afterStore = await cache.currentBytesAsync()
        XCTAssertEqual(afterStore, 12 * 1024)

        await cache.clearAsync()
        let afterClear = await cache.currentBytesAsync()
        XCTAssertEqual(afterClear, 0)

        XCTAssertNil(CinemaSeekIndex.parse(length: 0, regions: []))
        XCTAssertNil(CinemaSeekIndex.parse(length: 2048, regions: [(0, Data([0x1a, 0x45, 0xdf, 0xa3]))]))
    }

    func testEOFProtectionNeverMarksFailedStreamFinishedAndHeroFollowsSection() {
        XCTAssertEqual(
            CinemaPlaybackPolicy.decideEOF(streamFailed: true, canFallbackDirect: true, canRenewFreshStream: true),
            .fallbackDirect
        )
        XCTAssertEqual(
            CinemaPlaybackPolicy.decideEOF(streamFailed: true, canFallbackDirect: false, canRenewFreshStream: true),
            .renewFreshStream
        )
        XCTAssertEqual(
            CinemaPlaybackPolicy.decideEOF(streamFailed: true, canFallbackDirect: false, canRenewFreshStream: false),
            .showStreamError
        )
        XCTAssertEqual(
            CinemaPlaybackPolicy.decideEOF(streamFailed: false, canFallbackDirect: false, canRenewFreshStream: false),
            .markCompleted
        )

        let store = CinemaStore(loadAccount: false)
        let contCard = CinemaCard(id: "c1", type: "Episode", name: "继续看的一集", series: "某番", seriesId: "s1")
        let movieCard = CinemaCard(id: "m1", type: "Movie", name: "电影分类第一部")
        store.continueItems = [contCard]
        store.libraryItems = [movieCard]

        store.lastLibrarySection = .continueWatching
        XCTAssertEqual(store.preferredHeroCard()?.id, "c1")

        let moviesView = CinemaLibraryView(id: "movies", name: "电影", kind: "movies")
        store.lastLibrarySection = .library(moviesView)
        XCTAssertEqual(store.preferredHeroCard()?.id, "m1")
    }

    func testIOSImageLoaderContextAvoidsDiskReencodingForThumbnails() {
        let externalURL = URL(string: "https://lain.bgm.tv/pic/cover/l/demo.jpg")!
        let ctx = CinemaIOSImageLoader.sdContext(for: externalURL, targetPixelSize: CGSize(width: 360, height: 540))
        XCTAssertNotNil(ctx?[.imageThumbnailPixelSize])
        XCTAssertEqual(ctx?[.storeCacheType] as? Int, 2) // SDImageCacheType.memory
        XCTAssertEqual(ctx?[.originalStoreCacheType] as? Int, 1) // SDImageCacheType.disk

        let serverSizedURL = URL(string: "https://hakoniwa.example.com/api/cinema/img/123/Primary?w=360")!
        let sizedCtx = CinemaIOSImageLoader.sdContext(for: serverSizedURL, targetPixelSize: CGSize(width: 360, height: 540))
        XCTAssertNil(sizedCtx, "Server pre-sized URLs must skip client thumbnailing")
    }

    func testAnime4KIsolationAndChineseSubtitleDetection() {
        XCTAssertEqual(CinemaPlaybackPolicy.resolvedAnime4KPreset(seriesPrefRaw: "a_fast", localSeriesFallback: nil), .modeAFast)
        XCTAssertEqual(CinemaPlaybackPolicy.resolvedAnime4KPreset(seriesPrefRaw: nil, localSeriesFallback: nil), .off)
        XCTAssertTrue(CinemaPlaybackPolicy.isChineseSubtitleTrack(lang: "zh-cn", label: "SRT"))
        XCTAssertTrue(CinemaPlaybackPolicy.isChineseSubtitleTrack(lang: "", label: "繁体中字"))
        XCTAssertFalse(CinemaPlaybackPolicy.isChineseSubtitleTrack(lang: "eng", label: "English"))
    }

    func testIOSScheduleSearchQuickFiltersAndInspectorTabs() {
        XCTAssertEqual(
            CinemaIOSInspectorTab.allCases.map(\.rawValue),
            ["选集", "音轨", "字幕", "弹幕", "播放"]
        )

        let items = [
            CinemaScheduleItem(bgmId: 3, name: "药屋少女", nameJp: "薬屋のひとりごと", score: 7.4, inLibrary: true, unplayed: 0, subscribed: true),
            CinemaScheduleItem(bgmId: 1, name: "葬送的芙莉莲", nameJp: "葬送のフリーレン", score: 9.1, inLibrary: true, unplayed: 3, subscribed: true),
            CinemaScheduleItem(bgmId: 2, name: "孤独摇滚", nameJp: "ぼっち・ざ・ろっく", score: 8.8, inLibrary: false, unplayed: 0, subscribed: false),
        ]
        XCTAssertEqual(CinemaIOSScheduleTabView.filterAndSort(items: items, query: "フリーレン", filter: .all).map(\.name), ["葬送的芙莉莲"])
        XCTAssertEqual(CinemaIOSScheduleTabView.filterAndSort(items: items, query: "", filter: .following).map(\.name), ["葬送的芙莉莲", "药屋少女"])
        XCTAssertEqual(CinemaIOSScheduleTabView.filterAndSort(items: items, query: "", filter: .updated).map(\.name), ["葬送的芙莉莲"])
        XCTAssertEqual(CinemaIOSScheduleTabView.filterAndSort(items: items, query: "", filter: .topRated).map(\.name), ["葬送的芙莉莲", "孤独摇滚", "药屋少女"])
    }
}

private final class IOSColdStartStubProtocol: URLProtocol {
    override class func canInit(with request: URLRequest) -> Bool {
        request.url?.host == "ios-stub.cinema.test"
    }

    override class func canonicalRequest(for request: URLRequest) -> URLRequest { request }

    override func startLoading() {
        guard let url = request.url else { return }
        let body: String
        switch url.path {
        case "/api/me":
            body = #"{"kind":"owner","name":"demo_user","scopes":["*"]}"#
        case "/api/cinema":
            body = #"{"connected":true,"user":"demo_user","views":[],"continue":[]}"#
        default:
            body = #"{"id":"ios-ep-99","type":"Movie","name":"你的名字","original":"Your Name","overview":"","genres":[],"progress":{"position":0,"percent":0,"played":false}}"#
        }
        let resp = HTTPURLResponse(
            url: url, statusCode: 200, httpVersion: "HTTP/1.1",
            headerFields: ["Content-Type": "application/json"]
        )!
        client?.urlProtocol(self, didReceive: resp, cacheStoragePolicy: .notAllowed)
        client?.urlProtocol(self, didLoad: Data(body.utf8))
        client?.urlProtocolDidFinishLoading(self)
    }

    override func stopLoading() {}
}
