import AppKit
import XCTest
@testable import CinemaMac

final class CinemaMacTests: XCTestCase {
    @MainActor func testMouseMoveNeverRevealsChromeAndSingleClickTogglesControls() async throws {
        let window = NSPanel(contentRect: NSRect(x: 0, y: 0, width: 960, height: 540),
                             styleMask: [.borderless, .nonactivatingPanel], backing: .buffered, defer: false)
        let player = CinemaPlayerView(topInset: 0)
        window.contentView = player
        defer { player.close(immediate: true) }
        player.layoutSubtreeIfNeeded()
        let video = try XCTUnwrap(player.subviews.first { $0 is MPVMetalVideoView })
        let original = video.frame

        // 用户决定（ref）：鼠标移动绝不弹出控制栏，且绝不改变视频几何尺寸
        for pt in [NSPoint(x: 420, y: 240), NSPoint(x: 455, y: 265)] {
            let move = try XCTUnwrap(NSEvent.mouseEvent(
                with: .mouseMoved, location: pt, modifierFlags: [],
                timestamp: ProcessInfo.processInfo.systemUptime,
                windowNumber: window.windowNumber, context: nil, eventNumber: 0, clickCount: 0, pressure: 0
            ))
            player.mouseMoved(with: move)
        }
        player.layoutSubtreeIfNeeded()
        XCTAssertFalse(player.chromeVisible)
        XCTAssertEqual(video.frame, original)

        // 单击视频区域显隐控制栏（不暂停），且绝不改变视频尺寸
        for type in [NSEvent.EventType.leftMouseDown, .leftMouseUp] {
            let event = try XCTUnwrap(NSEvent.mouseEvent(
                with: type, location: NSPoint(x: 455, y: 265), modifierFlags: [],
                timestamp: ProcessInfo.processInfo.systemUptime,
                windowNumber: window.windowNumber, context: nil, eventNumber: 0, clickCount: 1, pressure: 1
            ))
            if type == .leftMouseDown { player.mouseDown(with: event) } else { player.mouseUp(with: event) }
        }
        try await Task.sleep(for: .milliseconds(320))
        player.layoutSubtreeIfNeeded()
        XCTAssertTrue(player.chromeVisible)
        XCTAssertEqual(video.frame, original)
    }

    @MainActor func testInspectorTabsAndFlowChipWrapping() {
        XCTAssertEqual(
            CinemaPanelTab.allCases.map(\.rawValue),
            ["选集", "音轨", "字幕", "弹幕", "播放"]
        )

        let chips: [NSView] = (0..<5).map { i in
            let btn = NSButton(title: "Anime4K 模式 \(i)", target: nil, action: nil)
            btn.bezelStyle = .rounded
            return btn
        }
        let flow = FlowChipContainerView(chips: chips, spacing: 6, lineSpacing: 6)
        flow.frame = NSRect(x: 0, y: 0, width: 160, height: 20)
        flow.layout()
        // 160pt 宽放不下 5 枚真实按钮胶囊，必然自动折行且高度远大于单行
        let uniqueRows = Set(chips.map { Int(round($0.frame.minY)) })
        XCTAssertGreaterThanOrEqual(uniqueRows.count, 3)
        XCTAssertGreaterThanOrEqual(flow.intrinsicContentSize.height, 70)
    }

    @MainActor func testSubtitleClearanceNeverShrinksVideo() {
        for height: CGFloat in [420, 780, 1080] {
            for movable in [true, false] {
                let shown = CinemaPlayerView.subtitleLayout(height: height, dockTop: 110, visible: true, movableText: movable)
                XCTAssertEqual(shown.bottom, 0)
                if movable {
                    XCTAssertGreaterThanOrEqual(height * CGFloat(100 - shown.position) / 100, 122)
                } else {
                    XCTAssertEqual(shown.position, 100)
                }
                let hidden = CinemaPlayerView.subtitleLayout(height: height, dockTop: 110, visible: false, movableText: movable)
                XCTAssertEqual(hidden.bottom, 0)
                XCTAssertEqual(hidden.position, 100)
            }
        }
    }

    func testBase64URLRoundTrip() {
        let raw = Data([0xDE, 0xAD, 0xBE, 0xEF, 0x00, 0xFF, 0x7F])
        let enc = Base64URL.encode(raw)
        XCTAssertFalse(enc.contains("+"))
        XCTAssertFalse(enc.contains("/"))
        XCTAssertFalse(enc.contains("="))
        XCTAssertEqual(Base64URL.decode(enc), raw)
    }

    func testSSEParserParsesStartNijikaAndDone() throws {
        var parser = SSEParser()
        XCTAssertNil(parser.consume("id: 1"))
        XCTAssertNil(parser.consume("event: nijika"))
        XCTAssertNil(parser.consume("data: {\"message_id\":42,\"said\":\"你好\",\"status\":\"streaming\",\"text\":\"正在看这一集\"}"))
        let ev = parser.consume("")
        XCTAssertEqual(ev?.id, 1)
        XCTAssertEqual(ev?.event, "nijika")
        let frame = try ChatSSEDecoder.decode(ev!)
        guard case let .nijika(seq, snap) = frame else {
            return XCTFail("Expected .nijika frame")
        }
        XCTAssertEqual(seq, 1)
        XCTAssertEqual(snap.messageId, 42)
        XCTAssertEqual(snap.text, "正在看这一集")
    }

    func testClientBuildsAuthenticatedRequestAndResolvesRelativeURL() throws {
        let sessionClient = try CinemaClient(server: "https://hakoniwa.example.com/", key: "stale-key", sessionToken: "sess-123")
        let req = try sessionClient.buildRequest("/api/cinema", method: "GET", body: nil, owner: true)
        XCTAssertEqual(req.url?.absoluteString, "https://hakoniwa.example.com/api/cinema")
        XCTAssertEqual(req.value(forHTTPHeaderField: "Origin"), "https://hakoniwa.example.com")
        XCTAssertEqual(req.value(forHTTPHeaderField: "Cookie"), "hk_session=sess-123")

        // 存在有效通行密钥会话时，非 owner 接口也优先走 hk_session，绝不被陈旧 API Key 干扰
        let readWithSession = try sessionClient.buildRequest("api/cinema/schedule", method: "GET", body: nil, owner: false)
        XCTAssertEqual(readWithSession.value(forHTTPHeaderField: "Cookie"), "hk_session=sess-123")
        XCTAssertNil(readWithSession.value(forHTTPHeaderField: "Authorization"))

        let keyOnlyClient = try CinemaClient(server: "https://hakoniwa.example.com/", key: "test-key", sessionToken: nil)
        let keyReq = try keyOnlyClient.buildRequest("api/cinema/search?q=eva", method: "GET", body: nil, owner: false)
        XCTAssertEqual(keyReq.value(forHTTPHeaderField: "Authorization"), "Bearer test-key")

        XCTAssertEqual(
            sessionClient.resolveURL("/api/cinema/img/123/Primary?w=360")?.absoluteString,
            "https://hakoniwa.example.com/api/cinema/img/123/Primary?w=360"
        )
        XCTAssertEqual(
            sessionClient.resolveURL("https://lain.bgm.tv/pic/cover/c/1.jpg")?.absoluteString,
            "https://lain.bgm.tv/pic/cover/c/1.jpg"
        )
    }

    func testMappedStatusCodeDistinguishesUnlaunchedMCPFallbackFromReal401() {
        let newURL = URL(string: "https://hakoniwa.example.com/api/cinema/new-endpoint")!
        let mcpFallback = HTTPURLResponse(
            url: newURL, statusCode: 401, httpVersion: nil,
            headerFields: ["WWW-Authenticate": "Bearer realm=\"mcp\""]
        )!
        let genericBearerOnMe = HTTPURLResponse(
            url: URL(string: "https://hakoniwa.example.com/api/me")!, statusCode: 401, httpVersion: nil,
            headerFields: ["WWW-Authenticate": "Bearer realm=\"mcp\""]
        )!
        let standardBearer = HTTPURLResponse(
            url: newURL, statusCode: 401, httpVersion: nil,
            headerFields: ["WWW-Authenticate": "Bearer"]
        )!
        XCTAssertEqual(CinemaClient.mappedStatusCode(for: mcpFallback, requestPath: "/api/cinema/new-endpoint"), 404)
        XCTAssertEqual(CinemaClient.mappedStatusCode(for: genericBearerOnMe, requestPath: "/api/me"), 401)
        XCTAssertEqual(CinemaClient.mappedStatusCode(for: standardBearer, requestPath: "/api/cinema/new-endpoint"), 401)
    }

    func testDecodeCinemaHomeAndRemainText() throws {
        let homeJSON = """
        {
          "connected": true,
          "user": "demo_user",
          "views": [{"id": "v1", "name": "番剧", "kind": "tvshows"}],
          "continue": [{
            "id": "ep1",
            "type": "Episode",
            "name": "孤独摇滚",
            "series": "孤独摇滚！",
            "series_id": "s1",
            "season": 1,
            "episode": 4,
            "poster": "/api/cinema/img/s1/Primary?w=360",
            "backdrop": "/api/cinema/img/s1/Backdrop?w=1600",
            "overview": "后藤一里来到下北泽。",
            "genres": ["音乐", "日常"],
            "rating": 9.1,
            "progress": {"position": 360, "duration": 1440, "percent": 25.0, "played": false}
          }]
        }
        """.data(using: .utf8)!

        let home = try CinemaJSON.decode(CinemaHomeResponse.self, from: homeJSON)
        XCTAssertTrue(home.connected)
        XCTAssertEqual(home.views.count, 1)
        XCTAssertEqual(home.continueItems.first?.displayTitle, "孤独摇滚！")
        XCTAssertEqual(home.continueItems.first?.episodeCode, "S01E04")
        XCTAssertEqual(home.continueItems.first?.detailTargetID, "s1")
        XCTAssertEqual(home.continueItems.first?.remainText, "剩 18 分钟")
    }

    func testScheduleDecodesBackendPosterField() throws {
        let json = """
        {
          "ok": true,
          "emby_synced": true,
          "subs_synced": true,
          "days": [{
            "id": 1,
            "label": "周一",
            "items": [{
              "bgm_id": 400602,
              "name": "葬送的芙莉莲",
              "poster": "https://lain.bgm.tv/pic/cover/l/frieren.jpg",
              "score": 8.9,
              "in_library": true,
              "emby_id": "999",
              "unplayed": 2,
              "subscribed": true
            }]
          }],
          "following": []
        }
        """.data(using: .utf8)!

        let resp = try CinemaJSON.decode(CinemaScheduleResponse.self, from: json)
        let first = try XCTUnwrap(resp.days.first?.items.first)
        XCTAssertEqual(first.poster, "https://lain.bgm.tv/pic/cover/l/frieren.jpg")
        XCTAssertEqual(first.cover, "https://lain.bgm.tv/pic/cover/l/frieren.jpg")
        XCTAssertEqual(first.unplayed, 2)
    }

    func testSortOptionsMatchBackendContract() {
        XCTAssertEqual(CinemaSortOption.added.rawValue, "added")
        XCTAssertEqual(CinemaSortOption.addedAsc.rawValue, "added_asc")
        XCTAssertEqual(CinemaSortOption.rating.rawValue, "rating")
        XCTAssertEqual(CinemaSortOption.ratingAsc.rawValue, "rating_asc")
        XCTAssertEqual(CinemaSortOption.year.rawValue, "year")
        XCTAssertEqual(CinemaSortOption.yearAsc.rawValue, "year_asc")
        XCTAssertEqual(CinemaSortOption.name.rawValue, "name")
        XCTAssertEqual(CinemaSortOption.nameDesc.rawValue, "name_desc")
        XCTAssertEqual(CinemaSortOption.random.rawValue, "random")
        XCTAssertEqual(CinemaSortOption.rating.toggledDirection(), .ratingAsc)
        XCTAssertEqual(CinemaSortOption.yearAsc.toggledDirection(), .year)
        XCTAssertEqual(CinemaSortOption.name.toggledDirection(), .nameDesc)
        XCTAssertFalse(CinemaSortOption.random.supportsDirection)
    }

    @MainActor
    func testExploreSortAvailableAndServerOrderPreserved() {
        XCTAssertEqual(ExploreSortOrder.available(for: .movie, archive: false), [.hot, .ratingDesc, .dateDesc])
        XCTAssertEqual(ExploreSortOrder.available(for: .tv, archive: false), [.hot, .ratingDesc, .dateDesc])
        XCTAssertEqual(ExploreSortOrder.available(for: .anime, archive: false), [.hot, .ratingDesc])
        XCTAssertEqual(ExploreSortOrder.available(for: .anime, archive: true), [.hot, .ratingDesc, .dateDesc])

        let discovery = CinemaDiscovery()
        let shelf = ExploreShelf(filter: .init())
        shelf.items = [
            ExploreTitle(kind: .movie, id: 10, title: "第一部", date: "2024-01-01"),
            ExploreTitle(kind: .movie, id: 20, title: "第二部", date: "2020-01-01"),
        ]
        shelf.sortOrder = .ratingDesc
        XCTAssertEqual(shelf.displayedItems(using: discovery).map(\.id), [10, 20])
        XCTAssertTrue(ExploreFilter(kind: .tv, sort: .dateDesc).path(2, fresh: false).contains("sort=date_desc"))
        XCTAssertTrue(ExploreFilter(kind: .movie, rated: true).path(1, fresh: false).contains("sort=rated"))
    }

    func testMediaTelemetryCompactLineFormatsBitrateAndNetworkSpeed() {
        let t = MPVCore.MediaTelemetry(
            width: 3840, height: 2160, videoCodec: "hevc", audioCodec: "truehd",
            audioChannels: "8", sampleRateKHz: 48, fps: 23.976, hwdec: "videotoolbox",
            gamma: "pq", primaries: "bt.2020", videoBitrateBps: 24_600_000,
            audioBitrateBps: 3_200_000, networkSpeedBps: 14.8 * 1024 * 1024,
            cacheDurationSec: 42.0, rate: 1.0, subDelay: 0, droppedFrames: 0, hdrOn: true
        )
        XCTAssertEqual(t.compactLine, "4K HEVC HDR · 24.6 Mbps · ↓ 14.8 MB/s · 缓冲 42s")
    }

    @MainActor
    func testDirectMediaLinkDetectionCoversLinksAndBareHashes() {
        XCTAssertTrue(CinemaStore.isDirectMediaLink("magnet:?xt=urn:btih:ABCDEF123456"))
        XCTAssertTrue(CinemaStore.isDirectMediaLink("https://115cdn.com/s/sw123456#abcd"))
        XCTAssertTrue(CinemaStore.isDirectMediaLink("https://www.themoviedb.org/movie/129"))
        XCTAssertTrue(CinemaStore.isDirectMediaLink("0123456789abcdef0123456789abcdef01234567")) // 40 hex
        XCTAssertTrue(CinemaStore.isDirectMediaLink("ABCDEFGHIJKLMNOPQRSTUVWXYZ234567"))        // 32 base32
        XCTAssertFalse(CinemaStore.isDirectMediaLink("千与千寻"))
        XCTAssertFalse(CinemaStore.isDirectMediaLink("Bocchi the Rock 2022"))
    }

    func testJobStatusFormatterRequiresVerifiedRefreshDetail() {
        let job = CinemaMediaJob(id: 7, title: "剧场版 孤独摇滚", status: "in_library", embyId: "101", tmdbId: "12345")
        let unverified = CinemaJobStatusFormatter.label(for: job, refresh: nil)
        XCTAssertEqual(unverified.text, "上次登记已入库 · 本次未核实")
        XCTAssertFalse(unverified.verifiedInLibrary)

        let refresh = CinemaMediaJobsRefresh(
            error: nil,
            details: [
                CinemaMediaJobsRefreshDetail(
                    id: 7, title: "剧场版 孤独摇滚", status: "in_library", tmdbId: "12345",
                    verified: true, recognized: true, skippedGeneric: false, error: nil
                )
            ]
        )
        let verified = CinemaJobStatusFormatter.label(for: job, refresh: refresh)
        XCTAssertEqual(verified.text, "本次核到已入库")
        XCTAssertTrue(verified.verifiedInLibrary)

        let submitted = CinemaMediaJob(id: 8, title: "某新番", status: "submitted")
        XCTAssertEqual(CinemaJobStatusFormatter.label(for: submitted, refresh: refresh).text, "已提交请求 · 入库未核实")
    }

    @MainActor
    func testPlaybackCompletionThresholdMatchesOriginal92PercentRule() {
        // 24 分钟番剧（1440s）：92% 为 1324.8s（剩余 115s 即算看完）
        XCTAssertFalse(CinemaPlayerWindowController.isCompleted(seconds: 1200, duration: 1440))
        XCTAssertTrue(CinemaPlayerWindowController.isCompleted(seconds: 1330, duration: 1440))
        // 2 小时电影（7200s）：最后 45 秒以内也算看完
        XCTAssertTrue(CinemaPlayerWindowController.isCompleted(seconds: 7160, duration: 7200))
    }

    @MainActor
    func testOptimisticLocalProgressUpdatesContinueAndLibraryWithoutReset() {
        let store = CinemaStore(loadAccount: false)
        let card = CinemaCard(id: "ep42", type: "Episode", name: "第4集", series: "番剧A", seriesId: "s1")
        store.continueItems = [card]
        store.libraryItems = [card]

        store.applyLocalProgress(itemID: "ep42", seconds: 720, duration: 1440, finished: false)
        XCTAssertEqual(store.continueItems.first?.progress.position, 720)
        XCTAssertEqual(store.continueItems.first?.progress.percent ?? 0, 50.0, accuracy: 0.1)
        XCTAssertEqual(store.libraryItems.first?.progress.position, 720)
        XCTAssertFalse(store.continueItems.first?.progress.played ?? true)

        store.applyLocalProgress(itemID: "ep42", seconds: 1400, duration: 1440, finished: true)
        XCTAssertTrue(store.continueItems.first?.progress.played ?? false)
        XCTAssertEqual(store.continueItems.first?.progress.position, 0)
    }

    func testSSEParserHandlesCRLFAndMultilineData() {
        var parser = SSEParser()
        XCTAssertNil(parser.consume("id: 9\r"))
        XCTAssertNil(parser.consume("event: done\r"))
        XCTAssertNil(parser.consume("data: line1\r"))
        XCTAssertNil(parser.consume("data: line2\r"))
        let ev = parser.consume("\r")
        XCTAssertEqual(ev?.id, 9)
        XCTAssertEqual(ev?.event, "done")
        XCTAssertEqual(ev?.data, "line1\nline2")
    }

    func testHomeSnapshotCacheAtomicRoundTripAndClear() {
        let testServer = "https://unit-test-\(UUID().uuidString.prefix(8)).example.invalid"
        defer { CinemaHomeSnapshotCache.clear(server: testServer) }

        let snap = CinemaHomeResponse(
            connected: true,
            detail: nil,
            user: "tester",
            views: [CinemaLibraryView(id: "v1", name: "电影", kind: "movies")],
            continueItems: [CinemaCard(id: "m1", type: "Movie", name: "你的名字。")]
        )
        CinemaHomeSnapshotCache.save(snap, server: testServer)
        let loaded = CinemaHomeSnapshotCache.load(server: testServer)
        XCTAssertEqual(loaded?.views.first?.name, "电影")
        XCTAssertEqual(loaded?.continueItems.first?.name, "你的名字。")

        CinemaHomeSnapshotCache.clear(server: testServer)
        XCTAssertNil(CinemaHomeSnapshotCache.load(server: testServer))
    }

    @MainActor
    func testDeepLinkRoutesItemAndSectionCorrectly() {
        let store = CinemaStore(loadAccount: false)
        store.client = try? CinemaClient(server: "http://127.0.0.1:8000", key: "", sessionToken: nil)
        store.me = CinemaMe(kind: "owner", name: "tester", scopes: ["*"])

        store.handleDeepLink(URL(string: "hkcinema://schedule")!)
        XCTAssertEqual(store.activeSection, .schedule)

        store.handleDeepLink(URL(string: "hakoniwa://space/cinema?item=series-99")!)
        XCTAssertEqual(store.detailStack.last, "series-99")

        store.handleDeepLink(URL(string: "hkcinema://ingest")!)
        XCTAssertEqual(store.activeSection, .ingest)

        // 重复 query 键不得崩溃，后者覆盖前者
        store.handleDeepLink(URL(string: "hakoniwa://space/cinema?item=first&item=second")!)
        XCTAssertEqual(store.detailStack.last, "second")

        // 退出登录必须立即清除 Toast，避免撤销/重试动作跨会话串写
        store.showToast("已标为看过", actionLabel: "撤销") {}
        XCTAssertNotNil(store.toast)
        store.signOut()
        XCTAssertNil(store.toast)
    }

    @MainActor
    func testBackdropImageViewHasNoIntrinsicSizeEvenWith1080pImage() {
        let iv = CinemaBackdropImageView()
        iv.image = NSImage(size: NSSize(width: 1920, height: 1080))
        XCTAssertEqual(iv.intrinsicContentSize.width, NSView.noIntrinsicMetric)
        XCTAssertEqual(iv.intrinsicContentSize.height, NSView.noIntrinsicMetric)
    }

    @MainActor
    func testPaginationLockIsSetSynchronouslyBeforeTaskStarts() {
        let store = CinemaStore(loadAccount: false)
        let view = CinemaLibraryView(id: "14206", name: "动画剧集", kind: "tvshows")
        store.libraryItems = [CinemaCard(id: "c1", type: "Series", name: "番剧1")]
        store.libraryTotal = 178
        XCTAssertFalse(store.isLoadingMore)

        // 同步调用后立刻置 isLoadingMore = true，防止同帧多张海报 onAppear 触发重复翻页请求
        store.startLibraryLoad(view: view, reset: false)
        XCTAssertTrue(store.isLoadingMore)
    }

    @MainActor
    func testLibraryCategorySwitchUsesSWRMemoryCacheInstantly() {
        UserDefaults.standard.removeObject(forKey: "cinema.mac.defaultSort")
        let store = CinemaStore(loadAccount: false)
        let view = CinemaLibraryView(id: "14200", name: "动画电影", kind: "movies")
        let cards = [
            CinemaCard(id: "m1", type: "Movie", name: "情书"),
            CinemaCard(id: "m2", type: "Movie", name: "千与千寻"),
        ]
        store.seedLibraryCache(viewID: view.id, items: cards, total: 92, fetchedAt: Date())

        store.selectSection(.library(view))
        XCTAssertEqual(store.libraryItems.map(\.id), ["m1", "m2"])
        XCTAssertEqual(store.libraryTotal, 92)
        XCTAssertEqual(store.heroCard?.id, "m1")
        XCTAssertFalse(store.isLoadingLibrary)
    }

    func testScheduleDecodingHandlesLivePayloadAndMixedTypes() throws {
        let liveJSON = """
        {
          "ok": true,
          "emby_synced": true,
          "subs_synced": true,
          "days": [{
            "id": 1,
            "label": "星期一",
            "items": [{
              "bgm_id": "390200",
              "name": "列女战纪：女娲石记",
              "name_jp": "列女战纪：女娲石记",
              "air_date": "2026-10-05",
              "score": "3.9",
              "poster": "https://lain.bgm.tv/pic/cover/l/1c/b4/390200_Z9jPp.jpg",
              "weekday_id": 1,
              "weekday_label": "星期一",
              "in_library": false,
              "emby_id": "",
              "unplayed": null,
              "subscribed": false
            }]
          }],
          "following": [{
            "bgm_id": 513878,
            "name": "赛博朋克：边缘行者 2",
            "name_jp": "Cyberpunk: Edgerunners 2",
            "air_date": "2026-10-20",
            "score": 5.5,
            "poster": "https://lain.bgm.tv/pic/cover/l/db/94/513878_5f77g.jpg",
            "weekday_id": 2,
            "weekday_label": "星期二",
            "in_library": true,
            "emby_id": 14452,
            "unplayed": 10,
            "subscribed": false
          }]
        }
        """.data(using: .utf8)!

        let resp = try CinemaJSON.decode(CinemaScheduleResponse.self, from: liveJSON)
        XCTAssertTrue(resp.ok)
        XCTAssertEqual(resp.days.first?.items.first?.bgmId, 390200)
        XCTAssertEqual(resp.days.first?.items.first?.score ?? 0, 3.9, accuracy: 0.01)
        XCTAssertEqual(resp.following.first?.embyId, "14452")
        XCTAssertEqual(resp.following.first?.unplayed, 10)

        let errJSON = #"{"ok": false, "error": "放送表拉不到：ConnectTimeout", "days": [], "following": []}"#.data(using: .utf8)!
        let errResp = try CinemaJSON.decode(CinemaScheduleResponse.self, from: errJSON)
        XCTAssertFalse(errResp.ok)
        XCTAssertEqual(errResp.error, "放送表拉不到：ConnectTimeout")
        XCTAssertTrue(errResp.days.isEmpty)
    }

    @MainActor
    func testNijikaChatBindResetsStateWhenClientChanges() throws {
        let c1 = try CinemaClient(server: "https://hakoniwa.example.com", key: "", sessionToken: "tok-1")
        let c2 = try CinemaClient(server: "https://hakoniwa.example.com", key: "", sessionToken: "tok-2")
        let chat = CinemaNijikaChat()
        chat.bind(client: c1) { true }
        XCTAssertTrue(chat.isCurrent)
        XCTAssertNil(chat.threadID)
        chat.bind(client: c2) { true }
        XCTAssertTrue(chat.isCurrent)
        XCTAssertNil(chat.threadID)
        XCTAssertTrue(chat.messages.isEmpty)
    }

    @MainActor
    func testMetalLayerIgnoresBogus1x1DrawableSize() {
        let layer = MPVMetalLayer()
        layer.drawableSize = CGSize(width: 2560, height: 1440)
        XCTAssertEqual(layer.drawableSize, CGSize(width: 2560, height: 1440))

        // MoltenVK 偶发写入 1×1 时必须被拦截，防止画面闪黑或锁死在 1×1
        layer.drawableSize = CGSize(width: 1, height: 1)
        XCTAssertEqual(layer.drawableSize, CGSize(width: 2560, height: 1440))
    }

    @MainActor
    func testMPVCoreInitializesMetalGpuNextPipelineCleanly() {
        let layer = MPVMetalLayer()
        layer.frame = CGRect(x: 0, y: 0, width: 1280, height: 720)
        layer.drawableSize = CGSize(width: 2560, height: 1440)
        let core = MPVCore(metalLayer: layer)
        defer { core.destroy() }

        XCTAssertNotNil(core.handle)
        XCTAssertEqual(core.string("vo"), "gpu-next")
        XCTAssertEqual(core.string("gpu-api"), "vulkan")
        XCTAssertEqual(core.string("gpu-context"), "moltenvk")
        XCTAssertEqual(core.string("hwdec"), "videotoolbox")
        XCTAssertEqual(core.string("target-colorspace-hint"), "yes")
        XCTAssertEqual(core.string("tone-mapping"), "auto")
        XCTAssertEqual(core.string("sub-font"), "PingFang SC")
        XCTAssertEqual(core.double("sub-border-size") ?? 0, 1.7, accuracy: 0.05)
        XCTAssertEqual(core.double("sub-shadow-offset") ?? 0, 1.5, accuracy: 0.05)
    }

    func testBufferSpeedFormatterFormatsBytesKilobytesAndMegabytes() {
        XCTAssertEqual(CinemaPlayerView.formatBufferSpeed(0), "缓冲中…")
        XCTAssertEqual(CinemaPlayerView.formatBufferSpeed(512), "512 B/s")
        XCTAssertEqual(CinemaPlayerView.formatBufferSpeed(640 * 1024), "640 KB/s")
        XCTAssertEqual(CinemaPlayerView.formatBufferSpeed(16 * 1024 * 1024 + 512 * 1024), "16.5 MB/s")
    }

    func testPreferredOriginalAudioTrackLocksOriginalOverRusDubMandarinDubAndCommentary() {
        XCTAssertEqual(CinemaPlaybackPolicy.mpvAudioLangPriority(for: "en"), "eng,en")
        XCTAssertEqual(CinemaPlaybackPolicy.mpvAudioLangPriority(for: "ja"), "jpn,ja")
        XCTAssertEqual(CinemaPlaybackPolicy.mpvAudioLangPriority(for: "yue"), "yue,chi,zho,zh")

        // 1. RuTor 33xRus + 5xEng：必须跳到英语无损主轨而非俄语轨或英文导演评论轨
        let rutorTracks = [
            CinemaAudioTrackCandidate(id: "1", label: "MVO · RUS · DTS-HD · 6 声道", lang: "rus", selected: true),
            CinemaAudioTrackCandidate(id: "2", label: "Director Commentary · ENG · AC3 · 2 声道", lang: "eng", selected: false),
            CinemaAudioTrackCandidate(id: "3", label: "ENG · AC3 · 6 声道", lang: "eng", selected: false),
            CinemaAudioTrackCandidate(id: "4", label: "Original · ENG · TRUEHD · 8 声道", lang: "eng", selected: false),
        ]
        XCTAssertEqual(
            CinemaPlaybackPolicy.preferredOriginalAudioTrack(tracks: rutorTracks, originalLanguage: "en"),
            "4"
        )

        // 2. DIY 国配混入日漫：必须锁日语原声而非国配
        let animeTracks = [
            CinemaAudioTrackCandidate(id: "1", label: "国语配音 · CHI · AAC · 2 声道", lang: "chi", selected: true),
            CinemaAudioTrackCandidate(id: "2", label: "日语原声 · JPN · FLAC · 2 声道", lang: "jpn", selected: false),
        ]
        XCTAssertEqual(
            CinemaPlaybackPolicy.preferredOriginalAudioTrack(tracks: animeTracks, originalLanguage: "ja"),
            "2"
        )

        // 3. 港片（纵横四海）：同时有国语和粤语时锁定粤语原声
        let hkTracks = [
            CinemaAudioTrackCandidate(id: "1", label: "国语 · CHI · DTS-HD · 6 声道", lang: "chi", selected: true),
            CinemaAudioTrackCandidate(id: "2", label: "粤语 · CHI · TRUEHD · 6 声道", lang: "chi", selected: false),
        ]
        XCTAssertEqual(
            CinemaPlaybackPolicy.preferredOriginalAudioTrack(tracks: hkTracks, originalLanguage: "yue"),
            "2"
        )

        // 4. 未知原声语种时若当前默认落到导评轨，自动切主轨
        let unknownTracks = [
            CinemaAudioTrackCandidate(id: "1", label: "导演评论音轨 · UND · AC3 · 2 声道", lang: "und", selected: true),
            CinemaAudioTrackCandidate(id: "2", label: "主音轨 · UND · DTS-HD · 6 声道", lang: "und", selected: false),
        ]
        XCTAssertEqual(
            CinemaPlaybackPolicy.preferredOriginalAudioTrack(tracks: unknownTracks, originalLanguage: nil),
            "2"
        )
    }

    func testCrossEpisodeVersionMatcherFindsClosestVersionByTokens() {
        let versions = [
            CinemaVersionMeta(id: "s1", name: "ep02.1080p.web", label: "1080P WEB-DL 日语", sizeGb: 1.2, playable: true, selected: true, specs: nil),
            CinemaVersionMeta(id: "s2", name: "ep02.4k.hdr.bdremux", label: "4K HDR BDREMUX 简中", sizeGb: 8.4, playable: true, selected: false, specs: nil),
        ]
        let hit = CinemaVersionMatcher.bestMatch(versions: versions, preferredLabel: "4K HDR BDREMUX 双语")
        XCTAssertEqual(hit?.id, "s2")
        XCTAssertNil(CinemaVersionMatcher.bestMatch(versions: versions, preferredLabel: "DVD 480P 粤语"))
    }

    @MainActor
    func testLibraryFiltersAreRememberedPerViewAndDetailSWRHitsInstantly() async {
        UserDefaults.standard.removeObject(forKey: "cinema.mac.defaultSort")
        defer { UserDefaults.standard.removeObject(forKey: "cinema.mac.defaultSort") }
        let store = CinemaStore(loadAccount: false)
        let v1 = CinemaLibraryView(id: "lib-anime", name: "动画剧集", kind: "tvshows")
        let v2 = CinemaLibraryView(id: "lib-movie", name: "动画电影", kind: "movies")
        store.seedLibraryCache(viewID: v1.id, sort: .rating, watched: .unplayed, genre: "科幻", items: [CinemaCard(id: "a1", type: "Series", name: "命运石之门")], total: 1)
        store.seedLibraryCache(viewID: v2.id, sort: .added, watched: .all, genre: "", items: [CinemaCard(id: "m1", type: "Movie", name: "情书")], total: 1)

        store.selectSection(.library(v1))
        store.updateLibraryFilter(genre: "科幻", watched: .unplayed, sort: .rating)
        store.selectSection(.library(v2))
        XCTAssertEqual(store.selectedGenre, "")
        XCTAssertEqual(store.watchedFilter, .all)

        // 切回动画剧集时自动恢复上次的筛选组合（科幻 + 未看 + 评分最高）
        store.selectSection(.library(v1))
        XCTAssertEqual(store.selectedGenre, "科幻")
        XCTAssertEqual(store.watchedFilter, .unplayed)
        XCTAssertEqual(store.sortOption, .rating)
        XCTAssertEqual(store.libraryItems.map(\.id), ["a1"])

        // 详情 SWR 缓存 0ms 瞬开
        let detailJSON = #"{"id":"m1","type":"Movie","name":"情书","original":"Love Letter","year":1995,"overview":"你好吗？我很好。","genres":["爱情"],"progress":{"position":120,"duration":7020,"percent":1.7,"played":false}}"#.data(using: .utf8)!
        let detail = try! CinemaJSON.decode(CinemaItemDetail.self, from: detailJSON)
        store.seedDetailCache(detail)
        await store.loadDetail(itemID: "m1")
        XCTAssertEqual(store.currentDetail?.id, "m1")
        XCTAssertEqual(store.currentDetail?.name, "情书")
        XCTAssertFalse(store.isLoadingDetail)
    }

    func testDanmakuWillClashPreventsRearEndCollision() {
        // 上一条在 t=0 以 150pt/s 进场，宽 180pt，屏幕宽 1200pt
        let lane = CinemaScrollLaneState(spawnTime: 0, width: 180, speedPtPerSec: 150)
        // t=1.0 时上一条尾部在 1200 - 150 + 180 = 1230 > 1200，必然相撞
        XCTAssertTrue(lane.willClash(now: 1.0, screenWidth: 1200, safeGap: 50, nextSpeed: 150))
        // t=2.0 时上一条尾部在 1080（距右边界 120 > safeGap 50），同速不追尾
        XCTAssertFalse(lane.willClash(now: 2.0, screenWidth: 1200, safeGap: 50, nextSpeed: 150))
        // 但若后发长弹幕速度高达 260pt/s：前条出屏需 1080/150 = 7.2s，后条到左边界仅 1200/260 = 4.61s -> 半路必追尾
        XCTAssertTrue(lane.willClash(now: 2.0, screenWidth: 1200, safeGap: 50, nextSpeed: 260))
    }

    func testDanmakuFilterKeywordRegexAndTraditionalToSimplified() {
        let parsed = CinemaDanmakuFilter.parseInput("剧透， /测试\\d+/ , [bad-regex")
        XCTAssertEqual(parsed.count, 3)

        let filter = CinemaDanmakuFilter(rules: ["剧透", "/^刷屏\\d+$/", "/[invalid/"])
        XCTAssertTrue(filter.isBlocked("小心前方剧透警告"))
        XCTAssertTrue(filter.isBlocked("刷屏666"))
        XCTAssertFalse(filter.isBlocked("这是一条正常弹幕"))

        let simplified = CinemaTextConverter.toSimplifiedChinese("進擊的巨人 最終季")
        XCTAssertTrue(simplified.contains("进击") || simplified.contains("巨人"))
    }

    func testDanmakuIntroDetectorAndDensityBuckets() {
        var items: [CinemaDanmakuItem] = (0..<30).map { i in
            CinemaDanmakuItem(t: Double(i) * 40.0, m: 1, c: "#ffffff", s: "普通弹幕 \(i)")
        }
        // 加入 3 条空降报点 + 1 条 1.5倍 干扰
        items.append(CinemaDanmakuItem(t: 52, m: 1, c: "#ffffff", s: "空降 2:22"))
        items.append(CinemaDanmakuItem(t: 55, m: 1, c: "#ffffff", s: "跳伞 2:21"))
        items.append(CinemaDanmakuItem(t: 58, m: 1, c: "#ffffff", s: "指挥官 跳到 2:23"))
        items.append(CinemaDanmakuItem(t: 60, m: 1, c: "#ffffff", s: "空降 1.5倍速看"))
        items.append(CinemaDanmakuItem(t: 143, m: 1, c: "#ffffff", s: "感谢指挥 空降成功"))

        let intro = CinemaDanmakuIntroDetector.detect(items: items, duration: 1440)
        XCTAssertNotNil(intro)
        XCTAssertEqual(intro?.source, "danmaku")
        XCTAssertEqual(intro?.end ?? 0, 142, accuracy: 2.0)
        XCTAssertGreaterThan(intro?.start ?? 0, 40)

        let buckets = CinemaDanmakuView.densityBuckets(items: items, duration: 1440, segments: 60)
        XCTAssertEqual(buckets.count, 60)
        XCTAssertEqual(Double(buckets.max() ?? 0), 1.0, accuracy: 0.001)
    }

    func testChapterOpEdDetectorHeuristicAndKeywords() {
        // 无关键词纯时长启发式：24 分钟番剧中的 90 秒片头与 88 秒片尾
        let unnamed: [(title: String, time: Double)] = [
            ("Chapter 1", 0),
            ("Chapter 2", 65),
            ("Chapter 3", 155),
            ("Chapter 4", 1320),
            ("Chapter 5", 1408),
        ]
        let detected = CinemaChapterOpEdDetector.detect(chapters: unnamed, duration: 1440)
        XCTAssertNotNil(detected)
        XCTAssertEqual(detected?.start ?? -1, 65, accuracy: 0.1)
        XCTAssertEqual(detected?.end ?? -1, 155, accuracy: 0.1)
        XCTAssertEqual(detected?.outro ?? -1, 1320, accuracy: 0.1)
    }

    @MainActor
    func testRecentSearchDedupCapAndPosterScaleClamp() {
        let store = CinemaStore(loadAccount: false)
        store.clearRecentSearches()
        store.recordRecentSearch("magnet:?xt=urn:btih:0123456789abcdef0123456789abcdef01234567")
        store.recordRecentSearch("a") // 太短忽略
        XCTAssertTrue(store.recentSearches.isEmpty)

        for i in 1...10 {
            store.recordRecentSearch("番剧 \(i)")
        }
        store.recordRecentSearch("番剧 3")
        XCTAssertEqual(store.recentSearches.count, CinemaStore.maxRecentSearches)
        XCTAssertEqual(store.recentSearches.first, "番剧 3")

        XCTAssertEqual(CinemaStore.clampPosterScale(0.2), 0.75, accuracy: 0.001)
        XCTAssertEqual(CinemaStore.clampPosterScale(2.5), 1.35, accuracy: 0.001)
        store.clearRecentSearches()
    }

    func testScheduleFilterAndMediaCandidatePartition() throws {
        let items = [
            CinemaScheduleItem(name: "葬送的芙莉莲", nameJp: "葬送のフリーレン", score: 9.1, inLibrary: true, unplayed: 3, subscribed: true),
            CinemaScheduleItem(name: "孤独摇滚", nameJp: "ぼっち・ざ・ろっく", score: 8.8, inLibrary: false, unplayed: 0, subscribed: false),
            CinemaScheduleItem(name: "药屋少女", nameJp: "薬屋のひとりごと", score: 8.5, inLibrary: true, unplayed: 0, subscribed: true),
        ]
        let jpHit = ScheduleView.filterAndSort(items: items, query: "フリーレン", filter: .all)
        XCTAssertEqual(jpHit.map(\.name), ["葬送的芙莉莲"])
        let updatedOnly = ScheduleView.filterAndSort(items: items, query: "", filter: .updated)
        XCTAssertEqual(updatedOnly.map(\.name), ["葬送的芙莉莲"])
        let unsubOnly = ScheduleView.filterAndSort(items: items, query: "", filter: .unsubscribed)
        XCTAssertEqual(unsubOnly.map(\.name), ["孤独摇滚"])

        let candJSON = """
        [
          {"pick":1,"recommended":true,"kind":"bt","title":"A 4K 合集","specs":{"resolution":"4K","has_zh_sub":true,"pack":true,"seeders":42,"dead_seed":false,"badges":["4K"]}},
          {"pick":2,"recommended":false,"kind":"bt","title":"B 1080P 死种","specs":{"resolution":"1080P","has_zh_sub":true,"pack":false,"seeders":0,"dead_seed":true,"badges":["1080P"]}},
          {"pick":3,"recommended":false,"kind":"bt","title":"C 1080P 生肉","specs":{"resolution":"1080P","has_zh_sub":false,"pack":false,"seeders":12,"dead_seed":false,"badges":["1080P"]}}
        ]
        """.data(using: .utf8)!
        let cands = try CinemaJSON.decode([CinemaMediaCandidate].self, from: candJSON)
        XCTAssertEqual(CinemaMediaCandidateFilter.availableResolutions(in: cands), ["4K", "1080P"])

        var filter = CinemaMediaCandidateFilter() // 默认过滤死种
        var part = filter.partition(cands)
        XCTAssertEqual(part.included.map(\.pick), [1, 3])
        XCTAssertEqual(part.excluded.map(\.pick), [2])

        filter.zhSubOnly = true
        filter.packFilter = .packOnly
        part = filter.partition(cands)
        XCTAssertEqual(part.included.map(\.pick), [1])
        XCTAssertEqual(part.excluded.map(\.pick), [2, 3])
    }

    func testImageLoaderContextSkipsRedundantResizeOnServerSizedURLs() {
        let serverURL = URL(string: "https://hakoniwa.example.com/api/cinema/img/123/Primary?w=400&tag=abc")!
        XCTAssertNil(CinemaImageLoader.sdContext(for: serverURL, targetPixelSize: CGSize(width: 360, height: 540)))

        let externalURL = URL(string: "https://lain.bgm.tv/pic/cover/l/db/94/513878.jpg")!
        let ctx = CinemaImageLoader.sdContext(for: externalURL, targetPixelSize: CGSize(width: 340, height: 510))
        XCTAssertNotNil(ctx)
        XCTAssertNotNil(ctx?[.imageThumbnailPixelSize])
        XCTAssertEqual(ctx?[.storeCacheType] as? Int, 2) // SDImageCacheType.memory
    }

    @MainActor
    func testMPVMetalVideoViewTracksWindowedToFullscreenResizeAndFilters1x1() {
        let view = MPVMetalVideoView(frame: NSRect(x: 0, y: 0, width: 1280, height: 720))
        XCTAssertTrue(view.wantsLayer)
        XCTAssertTrue(view.layer === view.metalLayer)

        var notifiedSizes: [CGSize] = []
        view.onDrawableSizeChanged = { notifiedSizes.append($0) }

        let scale = NSScreen.main?.backingScaleFactor ?? 2.0
        view.syncDrawableSize()
        XCTAssertEqual(view.metalLayer.drawableSize, CGSize(width: round(1280 * scale), height: round(720 * scale)))
        XCTAssertEqual(notifiedSizes.count, 1)

        // 相同尺寸重复 sync 不应重复触发回调
        view.syncDrawableSize()
        XCTAssertEqual(notifiedSizes.count, 1)

        // 模拟进入全屏：setFrameSize 应立即同步 layer.frame 与 drawableSize 并通知 mpv 唤醒
        view.setFrameSize(NSSize(width: 1470, height: 956))
        XCTAssertEqual(view.metalLayer.frame.size, CGSize(width: 1470, height: 956))
        XCTAssertEqual(view.metalLayer.drawableSize, CGSize(width: round(1470 * scale), height: round(956 * scale)))
        XCTAssertEqual(notifiedSizes.count, 2)

        // 过滤 MoltenVK 偶发 1x1 drawableSize 写入，保留有效全屏尺寸
        view.metalLayer.drawableSize = CGSize(width: 1, height: 1)
        XCTAssertEqual(view.metalLayer.drawableSize, CGSize(width: round(1470 * scale), height: round(956 * scale)))
    }

    func testAnimeScorePrefersBangumiAndSkipsIMDbFallback() {
        // 动画有 Bangumi 时优先展示星标
        XCTAssertEqual(CinemaScore.label("IMDb 7.3（431 人） · Bangumi 7.8", rating: nil, isAnime: true), "★ 7.8")
        // 动画缺 Bangumi 时不回退 IMDb（旁边留给豆瓣）
        XCTAssertNil(CinemaScore.label("IMDb 7.3（431 人）", rating: nil, isAnime: true))
        // 非动画正常展示 IMDb
        XCTAssertEqual(CinemaScore.label("IMDb 8.5（45,000 人）", rating: nil, isAnime: false), "IMDb 8.5（45,000 人）")
    }

    func testEpisodeRatingAndBuzzDecodeCleanly() throws {
        let epJSON = Data("""
        {
          "id": "ep1",
          "type": "Episode",
          "name": "Ozymandias",
          "is_anime": false,
          "season": 5,
          "episode": 14,
          "ep_rating": {"source": "imdb", "score": 10.0, "votes": 230000, "imdb_id": "tt2301451"},
          "progress": {"position": 0, "percent": 0, "played": false}
        }
        """.utf8)
        let card = try CinemaJSON.decode(CinemaCard.self, from: epJSON)
        XCTAssertEqual(card.epRating?.score, 10.0)
        XCTAssertEqual(card.epRating?.votes, 230000)
        XCTAssertEqual(card.epRating?.imdbId, "tt2301451")
        XCTAssertNil(card.epBuzz)

        let buzzJSON = Data("""
        {
          "id": "ep8",
          "type": "Episode",
          "name": "神回",
          "is_anime": true,
          "season": 1,
          "episode": 8,
          "ep_buzz": {"source": "bangumi", "comments": 188, "hot": true},
          "progress": {"position": 0, "percent": 0, "played": false}
        }
        """.utf8)
        let buzzCard = try CinemaJSON.decode(CinemaCard.self, from: buzzJSON)
        XCTAssertTrue(buzzCard.isAnime)
        XCTAssertEqual(buzzCard.epBuzz?.comments, 188)
        XCTAssertEqual(buzzCard.epBuzz?.hot, true)

        let exploreJSON = Data("""
        {
          "kind": "tv",
          "id": 1396,
          "title": "绝命毒师",
          "seasons": [{"number": 1, "count": 7, "date": "2008-01-20", "avg_score": 8.8}],
          "episode_ratings": [{"season": 1, "episode": 1, "score": 9.0, "votes": 45000, "imdb_id": "tt0959621"}]
        }
        """.utf8)
        let title = try CinemaJSON.decode(ExploreTitle.self, from: exploreJSON)
        XCTAssertEqual(title.seasons?.first?.avgScore, 8.8)
        XCTAssertEqual(title.episodeRatings?.first?.score, 9.0)
    }
}

@MainActor
final class PlaybackPreferenceTests: XCTestCase {
    func testSwitchAndCloseKeepOffsetsWithOriginalEpisode() async throws {
        let suite = UUID().uuidString
        let defaults = try XCTUnwrap(UserDefaults(suiteName: suite))
        defer { defaults.removePersistentDomain(forName: suite) }
        let prefs = CinemaPlaybackPreferences(defaults: defaults)
        var writes: [String] = []
        prefs.syncOffset = { writes.append("\($0)/\($1)/\($2)") }
        prefs.saveOffset(series: "A", item: "1", offset: 0.1)
        prefs.saveOffset(series: "A", item: "1", offset: 0.5)
        prefs.saveOffset(series: "B", item: "2", offset: -1)
        XCTAssertEqual(writes, ["A/1/0.5"])
        prefs.flush()
        prefs.flush()
        XCTAssertEqual(writes, ["A/1/0.5", "B/2/-1.0"])
        prefs.saveOffset(series: "B", item: "2", offset: 0)
        try await Task.sleep(for: .milliseconds(800))
        XCTAssertEqual(writes, ["A/1/0.5", "B/2/-1.0", "B/2/0.0"])
        XCTAssertNil(defaults.object(forKey: "cinema.subDelay.2"))
    }

    func testImmediateCloseKeepsVolumeAndLocalMovieOffset() throws {
        let suite = UUID().uuidString
        let defaults = try XCTUnwrap(UserDefaults(suiteName: suite))
        defer { defaults.removePersistentDomain(forName: suite) }
        do {
            let prefs = CinemaPlaybackPreferences(defaults: defaults)
            prefs.syncOffset = { _, _, _ in XCTFail("单片只保存本地偏移") }
            prefs.saveVolume(75)
            prefs.saveVolume(0)
            prefs.saveOffset(series: "", item: "movie", offset: 0.5)
            prefs.flush()
        }
        XCTAssertEqual(defaults.object(forKey: "cinema.volume") as? Double, 0)
        XCTAssertEqual(defaults.double(forKey: "cinema.subDelay.movie"), 0.5)
    }

    func testEscapeExitsFullscreenBeforeClosingPlayer() throws {
        let window = NSPanel(contentRect: NSRect(x: 0, y: 0, width: 960, height: 540),
                             styleMask: [.borderless, .nonactivatingPanel], backing: .buffered, defer: false)
        let player = CinemaPlayerView(topInset: 0)
        window.contentView = player
        defer { player.close(immediate: true) }

        var toggledFullscreen = 0
        player.onToggleFullscreen = { toggledFullscreen += 1 }
        player.setFullscreenState(true)

        let esc = try XCTUnwrap(NSEvent.keyEvent(
            with: .keyDown,
            location: .zero,
            modifierFlags: [],
            timestamp: ProcessInfo.processInfo.systemUptime,
            windowNumber: window.windowNumber,
            context: nil,
            characters: "\u{1B}",
            charactersIgnoringModifiers: "\u{1B}",
            isARepeat: false,
            keyCode: 53
        ))
        player.keyDown(with: esc)
        XCTAssertEqual(toggledFullscreen, 1)
        XCTAssertFalse(player.isClosing)
    }

    func testSeekBarTipAttachesToExternalHostOutsideDockClipping() {
        let host = NSView(frame: NSRect(x: 0, y: 0, width: 900, height: 500))
        let dock = CinemaGlassBox(radius: 18, tintAlpha: 0.56)
        dock.frame = NSRect(x: 40, y: 18, width: 820, height: 84)
        let seek = SeekBar(frame: NSRect(x: 18, y: 50, width: 780, height: 24))
        dock.addSubview(seek)
        host.addSubview(dock)
        seek.attachTip(to: host)

        XCTAssertTrue(host.subviews.contains { $0 is CinemaGlassBox && $0 !== dock })
        XCTAssertTrue(seek.subviews.isEmpty)
    }

    func testDiscoveryClearUnconfirmedReceiptOnlyUnlocksUnconfirmed() {
        let disc = CinemaDiscovery()
        disc.receipts["movie/1/0"] = ExploreReceipt(ok: false, status: "unconfirmed", message: "未确认")
        disc.receipts["movie/2/0"] = ExploreReceipt(ok: true, status: "submitted", message: "已登记", jobId: 7)

        disc.clearUnconfirmedReceipt(for: "movie/1/0")
        disc.clearUnconfirmedReceipt(for: "movie/2/0")

        XCTAssertNil(disc.receipts["movie/1/0"])
        XCTAssertEqual(disc.receipts["movie/2/0"]?.jobId, 7)
    }

    func testCancelHeroPreviewAndRememberLastLibrarySection() async throws {
        let store = CinemaStore(loadAccount: false)
        let first = CinemaCard(id: "a", type: "Movie", name: "片甲")
        let second = CinemaCard(id: "b", type: "Movie", name: "片乙")
        store.heroCard = first

        store.previewHero(second)
        store.cancelHeroPreview()
        try await Task.sleep(for: .milliseconds(300))
        XCTAssertEqual(store.heroCard?.id, "a")

        let lib = CinemaLibraryView(id: "movies", name: "电影", kind: "movies")
        store.selectSection(.library(lib))
        XCTAssertEqual(store.lastLibrarySection, .library(lib))
        store.selectSection(.discover)
        XCTAssertEqual(store.lastLibrarySection, .library(lib))
        store.selectSection(store.lastLibrarySection)
        XCTAssertEqual(store.activeSection, .library(lib))
    }

    func testExploreWarmChartKeyMatchesRatingDescSelectionAndOpenExploreResetsSort() {
        let warmRatedKey = ExploreFilter(kind: .movie, rated: true, sort: .ratingDesc)
        var userSelected = ExploreFilter(kind: .movie)
        userSelected.sort = .ratingDesc
        userSelected.rated = true
        XCTAssertEqual(warmRatedKey, userSelected)

        let store = CinemaStore(loadAccount: false)
        store.discovery.explore.sortOrder = .dateDesc
        store.openExplore("怪形", kind: .movie)
        XCTAssertEqual(store.discovery.explore.sortOrder, .hot)
        XCTAssertEqual(store.discovery.explore.filter.query, "怪形")
    }

    func testEffectiveNijikaContextFollowsBrowseStateAndWallFocusMovesSafely() {
        let store = CinemaStore(loadAccount: false)
        let a = CinemaCard(id: "a", type: "Movie", name: "怪形")
        let b = CinemaCard(id: "b", type: "Movie", name: "银翼杀手")
        let c = CinemaCard(id: "c", type: "Movie", name: "攻壳机动队")
        store.heroCard = a
        XCTAssertEqual(store.effectiveNijikaContext.title, "怪形")

        store.moveWallFocus(delta: 1, cards: [a, b, c])
        XCTAssertEqual(store.focusedWallCardID, "a")
        store.moveWallFocus(delta: 1, cards: [a, b, c])
        XCTAssertEqual(store.focusedWallCardID, "b")
        XCTAssertEqual(store.effectiveNijikaContext.title, "银翼杀手")
        store.moveWallFocus(delta: 10, cards: [a, b, c])
        XCTAssertEqual(store.focusedWallCardID, "c")

        store.openAskNijika(itemID: "x", title: "手动台词", subtitle: "00:12:34")
        XCTAssertEqual(store.effectiveNijikaContext.title, "手动台词")
        store.popDetail()
        XCTAssertFalse(store.hasExplicitNijikaContext)
    }

    func testThumbnailerBucketQuantizationAndSeekBarABLoop() {
        XCTAssertEqual(CinemaThumbnailer.bucketKey(for: 0), 0)
        XCTAssertEqual(CinemaThumbnailer.bucketKey(for: 7.4), 5)
        XCTAssertEqual(CinemaThumbnailer.bucketKey(for: 7.6), 10)
        XCTAssertEqual(CinemaThumbnailer.bucketKey(for: -5), 0)

        let seek = SeekBar(frame: NSRect(x: 0, y: 0, width: 400, height: 24))
        seek.duration = 1200
        seek.abLoopRange = (120, 240)
        XCTAssertEqual(seek.abLoopRange?.a, 120)
        XCTAssertEqual(seek.abLoopRange?.b, 240)
    }

    func testDiscoveryInLibraryJobShowsVerifiedGreen() {
        let exploreJob = CinemaMediaJob(id: 99, title: "怪形", status: "in_library", kind: "探索入库", embyId: "501")
        let formatted = CinemaJobStatusFormatter.label(for: exploreJob, refresh: nil)
        XCTAssertEqual(formatted.text, "已入库")
        XCTAssertTrue(formatted.verifiedInLibrary)
    }

    func testSameOriginProxyStreamAuthHeadersNeverLeakToThirdPartyCDN() throws {
        let client = try CinemaClient(server: "https://hakoniwa.example.com", key: "", sessionToken: "tok_secret_123")
        let sameOrigin = client.mpvAuthHeaderFields(for: "https://hakoniwa.example.com/api/cinema/stream/42/src1")
        XCTAssertNotNil(sameOrigin)
        XCTAssertTrue(sameOrigin?.contains("Cookie: hk_session=tok_secret_123") == true)

        let thirdParty = client.mpvAuthHeaderFields(for: "https://cdn.115cdn.net/video.mkv?pickcode=abc")
        XCTAssertNil(thirdParty, "Third-party CDN URLs must never receive Hakoniwa session headers")
    }

    func testCinemaDiskCacheTracksBytesAndClearsCleanly() async throws {
        let dir = FileManager.default.temporaryDirectory.appending(path: "cinema-cache-test-\(UUID().uuidString)")
        defer { try? FileManager.default.removeItem(at: dir) }
        try FileManager.default.createDirectory(at: dir, withIntermediateDirectories: true)
        let cache = CinemaDiskCache(root: dir, limit: 1024 * 1024)
        cache.store(Data(repeating: 0xAA, count: 4096), key: "chunkkey", start: 0, total: 8192)
        let bytes = await cache.currentBytesAsync()
        XCTAssertEqual(bytes, 4096)
        XCTAssertEqual(cache.currentBytes(), 4096)
        cache.clearAll()
        XCTAssertEqual(cache.currentBytes(), 0)
    }

    func testCinemaReader403And410FallbackToOriginalRe302AndReadsAllBytes() async throws {
        for expiredStatus in [403, 410] {
            let state = RedirectExpiryStubState(expiredStatusCode: expiredStatus)
            RedirectExpiryStubProtocol.activeState = state
            defer { RedirectExpiryStubProtocol.activeState = nil }

            let cacheDir = FileManager.default.temporaryDirectory.appending(path: "cinema-reader-403-\(UUID().uuidString)")
            defer { try? FileManager.default.removeItem(at: cacheDir) }
            let cache = CinemaDiskCache(root: cacheDir, limit: 1024 * 1024)

            var cfg = CinemaReader.Config.default
            cfg.headerSize = 1024
            cfg.bodySize = 1024
            cfg.firstByteHedgeDelay = 10
            cfg.slowHedgeDelay = 10
            cfg.idleTimeout = 10

            let originURL = URL(string: "https://origin.cinema.test/video.mkv")!
            let reader = CinemaReader(url: originURL, cache: cache, config: cfg, protocolClasses: [RedirectExpiryStubProtocol.self])
            defer { reader.cancel() }

            let (totalSize, fullData, failed): (Int64, Data, Bool) = await withCheckedContinuation { cont in
                DispatchQueue.global(qos: .userInitiated).async {
                    let sz = reader.size()
                    var out = Data()
                    var buf = [CChar](repeating: 0, count: 512)
                    while out.count < 2048 {
                        let n = buf.withUnsafeMutableBufferPointer { ptr in
                            reader.read(ptr.baseAddress!, UInt64(ptr.count))
                        }
                        if n <= 0 { break }
                        buf.withUnsafeBytes { raw in
                            out.append(contentsOf: raw.prefix(Int(n)))
                        }
                    }
                    cont.resume(returning: (sz, out, reader.didFail))
                }
            }

            XCTAssertEqual(totalSize, 2048, "Status \(expiredStatus): size should be 2048")
            XCTAssertFalse(failed, "Status \(expiredStatus): reader must recover from expired CDN link")
            XCTAssertEqual(fullData.count, 2048)
            XCTAssertEqual(Data(fullData.prefix(1024)), Data(repeating: 0x11, count: 1024))
            XCTAssertEqual(Data(fullData.suffix(1024)), Data(repeating: 0x22, count: 1024))
            XCTAssertEqual(
                state.snapshotEvents(),
                ["origin->302->cdn1", "cdn1:206:0-1023", "cdn1:\(expiredStatus):1024-2047", "origin->302->cdn2", "cdn2:206:1024-2047"],
                "Status \(expiredStatus): must re-resolve 302 via original after CDN expiry"
            )
        }
    }

    func testCinemaCuesMalformedAndEmptyInputSafety() {
        XCTAssertNil(CinemaSeekIndex.parse(length: 0, regions: []))
        XCTAssertNil(CinemaSeekIndex.parse(length: 1024, regions: []))
        XCTAssertNil(CinemaSeekIndex.parse(length: 1024, regions: [(0, Data()), (1024, Data())]))
        XCTAssertNil(CinemaSeekIndex.parse(length: -10, regions: [(0, Data([0x1a, 0x45, 0xdf, 0xa3]))]))

        // 畸形/截断的 EBML Matroska 魔数与随机垃圾字节：必须安全返回 nil，绝不崩溃
        let truncatedEBML = Data([0x1a, 0x45, 0xdf, 0xa3, 0x9f, 0x42, 0x86, 0x81, 0x01, 0xff, 0xfe])
        let garbageTail = Data((0..<256).map { UInt8(($0 * 37) & 0xff) })
        XCTAssertNil(CinemaSeekIndex.parse(length: 4096, regions: [(0, truncatedEBML), (4096 - Int64(garbageTail.count), garbageTail)]))

        let zeroBuf = Data(repeating: 0, count: 2048)
        XCTAssertNil(CinemaSeekIndex.parse(length: 2048, regions: [(0, zeroBuf)]))

        // 有效索引的二分查找与异常浮点输入边界
        let idx = CinemaSeekIndex(points: [
            .init(time: 0, offset: 4096),
            .init(time: 10, offset: 500_000),
            .init(time: 30, offset: 1_800_000),
        ])
        XCTAssertNil(idx.offset(at: .nan))
        XCTAssertNil(idx.offset(at: -.infinity))
        XCTAssertNil(idx.offset(at: -1))
        XCTAssertEqual(idx.offset(at: 0), 4096)
        XCTAssertEqual(idx.offset(at: 15), 500_000)
        XCTAssertEqual(idx.offset(at: 999), 1_800_000)
    }

    func testColdStartPendingDeepLinkAutoConsumedAfterLoginRestore() async throws {
        let cfg = URLSessionConfiguration.ephemeral
        cfg.protocolClasses = [ColdStartDeepLinkStubProtocol.self]
        let stubSession = URLSession(configuration: cfg)
        let client = try CinemaClient(server: "https://stub.cinema.test", key: "", sessionToken: "valid-token", session: stubSession)

        let store = CinemaStore(loadAccount: false)
        store.client = client
        XCTAssertFalse(store.isSignedIn)

        // 冷启动阶段在尚未恢复登录身份前收到深链：先暂存不丢弃
        store.handleDeepLink(URL(string: "hkcinema://item/cold-42")!)
        XCTAssertTrue(store.detailStack.isEmpty)

        // 恢复会话完成后自动消费 pendingDeepLink
        await store.restoreSessionIfPossible()
        XCTAssertTrue(store.isSignedIn)
        XCTAssertEqual(store.detailStack.last, "cold-42")
    }

    func testThumbnailerPixelFormatValidationAndPictureColorAndCacheHelpers() {
        let bgra = CinemaThumbnailer.bitmapInfo(forPixelFormat: "bgra")
        let bgr0 = CinemaThumbnailer.bitmapInfo(forPixelFormat: "bgr0")
        let rgba = CinemaThumbnailer.bitmapInfo(forPixelFormat: "rgba")
        let argb = CinemaThumbnailer.bitmapInfo(forPixelFormat: "argb")
        XCTAssertNotNil(bgra)
        XCTAssertEqual(bgra, bgr0)
        XCTAssertTrue(bgra?.contains(.byteOrder32Little) == true)
        XCTAssertTrue(rgba?.contains(.byteOrder32Big) == true)
        XCTAssertNotEqual(bgra, rgba)
        XCTAssertNotNil(argb)
        XCTAssertNil(CinemaThumbnailer.bitmapInfo(forPixelFormat: ""))
        XCTAssertNil(CinemaThumbnailer.bitmapInfo(forPixelFormat: "yuv420p"))

        XCTAssertEqual(CinemaPlayerView.formatCacheBytes(0), "0 MB")
        XCTAssertEqual(CinemaPlayerView.formatCacheBytes(2048), "2 KB")
        XCTAssertEqual(CinemaPlayerView.formatCacheBytes(15 * 1024 * 1024), "15.0 MB")
        XCTAssertEqual(CinemaPlayerView.formatCacheBytes(2 * 1024 * 1024 * 1024), "2.00 GB")

        let player = CinemaPlayerView(topInset: 0)
        defer { player.close(immediate: true) }
        player.setVideoColorParam("brightness", value: 180)
        player.setVideoColorParam("contrast", value: -150)
        player.setVideoColorParam("saturation", value: 25)
        player.setVideoColorParam("gamma", value: -10)
        XCTAssertEqual(player.videoBrightness, 100)
        XCTAssertEqual(player.videoContrast, -100)
        XCTAssertEqual(player.videoSaturation, 25)
        XCTAssertEqual(player.videoGamma, -10)
        XCTAssertTrue(player.hasCustomVideoColor)

        player.resetVideoColorParams()
        XCTAssertEqual(player.videoBrightness, 0)
        XCTAssertEqual(player.videoContrast, 0)
        XCTAssertEqual(player.videoSaturation, 0)
        XCTAssertEqual(player.videoGamma, 0)
        XCTAssertFalse(player.hasCustomVideoColor)
    }

    func testEOFAndStreamRetryPolicyNeverMarksFailedStreamCompleted() {
        XCTAssertEqual(
            CinemaPlaybackPolicy.decideEOF(streamFailed: false, canFallbackDirect: true, canRenewFreshStream: true),
            .markCompleted
        )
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

        var budget = CinemaStreamRetryBudget()
        budget.beginSession(itemID: "movie-1")
        XCTAssertTrue(budget.consumeDirectFallback())
        XCTAssertFalse(budget.consumeDirectFallback())
        XCTAssertTrue(budget.consumeFreshRenewal())
        XCTAssertFalse(budget.consumeFreshRenewal())
        // 连续稳定播放满 60 秒后应恢复续期预算，避免 2 小时电影中途直链过期两次卡死
        for _ in 0..<30 {
            budget.markPlaybackProgress(deltaSeconds: 2.0)
        }
        XCTAssertTrue(budget.consumeFreshRenewal())
        // 切新片自动重置
        budget.beginSession(itemID: "movie-2")
        XCTAssertTrue(budget.consumeDirectFallback())
        XCTAssertTrue(budget.consumeFreshRenewal())
    }

    func testDiskCacheCurrentBytesLoadsIndexAndPreservesLRUEviction() async throws {
        let dir = FileManager.default.temporaryDirectory.appending(path: "cinema-mac-cache-lru-\(UUID().uuidString)")
        defer { try? FileManager.default.removeItem(at: dir) }

        let key = "testpickcodekey"
        let writer = CinemaDiskCache(root: dir, limit: 12 * 1024)
        writer.store(Data(repeating: 0xAA, count: 6 * 1024), key: key, start: 0, total: 18 * 1024)
        writer.store(Data(repeating: 0xBB, count: 6 * 1024), key: key, start: 6 * 1024, total: 18 * 1024)
        // 等待后台写入落盘
        let written = await writer.currentBytesAsync()
        XCTAssertEqual(written, 12 * 1024)

        // 放入一个损坏/孤儿文件，验证首次 currentBytesAsync 走完整 loadIndex 清理并准确载入 entries
        try Data(repeating: 0xFF, count: 4096).write(to: dir.appending(path: "orphan.tmp"))

        let reader = CinemaDiskCache(root: dir, limit: 12 * 1024)
        let bytesBefore = await reader.currentBytesAsync()
        XCTAssertEqual(bytesBefore, 12 * 1024, "Orphan file must be cleaned and valid entries must be indexed")

        // 写入新 6KB 分片时，必须触发淘汰旧分片使总占用不超过 12KB（修复旧版 indexed=true 但 entries 为空导致无限吃盘）
        reader.store(Data(repeating: 0xCC, count: 6 * 1024), key: key, start: 12 * 1024, total: 18 * 1024)
        let bytesAfter = await reader.currentBytesAsync()
        XCTAssertLessThanOrEqual(bytesAfter, 12 * 1024)
        XCTAssertEqual(bytesAfter, 12 * 1024)

        await reader.clearAsync()
        let bytesCleared = await reader.currentBytesAsync()
        XCTAssertEqual(bytesCleared, 0)
    }

    func testChineseSubtitleDetectionAndAnime4KIsolation() {
        XCTAssertTrue(CinemaPlaybackPolicy.isChineseSubtitleTrack(lang: "zh-hans", label: "ASS"))
        XCTAssertTrue(CinemaPlaybackPolicy.isChineseSubtitleTrack(lang: "chi", label: "Sub 1"))
        XCTAssertTrue(CinemaPlaybackPolicy.isChineseSubtitleTrack(lang: "", label: "简日双语"))
        XCTAssertTrue(CinemaPlaybackPolicy.isChineseSubtitleTrack(lang: "", label: "CHS · ASS"))
        XCTAssertFalse(CinemaPlaybackPolicy.isChineseSubtitleTrack(lang: "eng", label: "English"))
        XCTAssertFalse(CinemaPlaybackPolicy.isChineseSubtitleTrack(lang: "jpn", label: "日本語"))

        XCTAssertEqual(CinemaPlaybackPolicy.resolvedAnime4KPreset(seriesPrefRaw: "a_hq", localSeriesFallback: nil), .modeAHQ)
        XCTAssertEqual(CinemaPlaybackPolicy.resolvedAnime4KPreset(seriesPrefRaw: "", localSeriesFallback: "b_hq"), .modeBHQ)
        XCTAssertEqual(CinemaPlaybackPolicy.resolvedAnime4KPreset(seriesPrefRaw: nil, localSeriesFallback: nil), .off)
        XCTAssertEqual(CinemaPlaybackPolicy.resolvedAnime4KPreset(seriesPrefRaw: "", localSeriesFallback: nil), .off)
    }

    func testPendingProgressStoreDeduplicatesAndFlushesOnRecovery() async throws {
        let suiteName = "cinema.test.pending.\(UUID().uuidString)"
        let defaults = UserDefaults(suiteName: suiteName)!
        defer { defaults.removePersistentDomain(forName: suiteName) }

        let progressStore = CinemaPendingProgressStore(defaults: defaults, storageKey: "pending")
        let server = "https://stub.cinema.test"
        progressStore.enqueue(CinemaPendingProgressEntry(
            server: server, itemID: "ep1", seconds: 120, watched: 45, finished: false, watchID: "w1", updatedAt: Date()
        ))
        progressStore.enqueue(CinemaPendingProgressEntry(
            server: server, itemID: "ep1", seconds: 260, watched: 95, finished: false, watchID: "w1", updatedAt: Date()
        ))
        XCTAssertEqual(progressStore.entries(forServer: server).count, 1)
        XCTAssertEqual(progressStore.entries(forServer: server).first?.seconds, 260)

        let cfg = URLSessionConfiguration.ephemeral
        cfg.protocolClasses = [ColdStartDeepLinkStubProtocol.self]
        let client = try CinemaClient(server: server, key: "k", sessionToken: nil, session: URLSession(configuration: cfg))
        let synced = await progressStore.flush(using: client, server: server)
        XCTAssertEqual(synced, 1)
        XCTAssertTrue(progressStore.entries(forServer: server).isEmpty)
    }

    @MainActor
    func testDetailPersonPopPriorityAndWorkVisitWithoutSwallow() throws {
        let store = CinemaStore(loadAccount: false)
        let cfg = URLSessionConfiguration.ephemeral
        cfg.protocolClasses = [ColdStartDeepLinkStubProtocol.self]
        store.client = try CinemaClient(server: "https://stub.cinema.test", key: "k", sessionToken: nil, session: URLSession(configuration: cfg))

        store.detailStack = ["movie-100"]
        let director = ExplorePerson(id: 55, name: "新海诚", role: "导演", image: "")
        store.openDetailPerson(director, path: "api/cinema/discover/person/55")
        XCTAssertNotNil(store.detailPerson)

        // 第一次返回（Esc / ⌘[ / 返回手势）必须优先关闭演职员墙，保留底层电影详情页
        store.popDetail()
        XCTAssertNil(store.detailPerson)
        XCTAssertEqual(store.detailStack, ["movie-100"])

        // 再次打开人物墙并点击一部未入库作品 -> 正确进入探索详情，不被守卫吞掉
        store.openDetailPerson(director, path: "api/cinema/discover/person/55")
        let work = ExploreTitle(kind: .movie, id: 777, title: "铃芽之旅")
        store.visitWorkFromDetailPerson(work)
        XCTAssertNil(store.detailPerson)
        XCTAssertTrue(store.detailStack.isEmpty)
        XCTAssertEqual(store.discovery.selected?.id, 777)

        // 直接调用 discovery.visit（即便当前未从探索页进入）也不应静默吞掉
        let disc = CinemaDiscovery()
        disc.visit(work, client: store.client)
        XCTAssertEqual(disc.selected?.id, 777)
    }

    func testThumbnailerBackoffAndCircuitBreaker() {
        let thumb = CinemaThumbnailer()
        thumb.prepare(url: "https://cdn.example.invalid/video.mkv")
        XCTAssertTrue(thumb.shouldAttemptLoad(now: 100))

        thumb.recordLoadFailure(now: 100)
        XCTAssertFalse(thumb.shouldAttemptLoad(now: 102))
        XCTAssertTrue(thumb.shouldAttemptLoad(now: 106))

        thumb.recordLoadFailure(now: 106)
        XCTAssertFalse(thumb.shouldAttemptLoad(now: 115))
        XCTAssertTrue(thumb.shouldAttemptLoad(now: 122))

        thumb.recordLoadFailure(now: 122)
        // 连续 3 次失败后对当前失效链接熔断
        XCTAssertFalse(thumb.shouldAttemptLoad(now: 1000))

        // 换新直链后恢复
        thumb.prepare(url: "https://cdn.example.invalid/video-fresh.mkv")
        XCTAssertTrue(thumb.shouldAttemptLoad(now: 1000))
    }
}

// MARK: - URLProtocol Test Stubs

private final class RedirectExpiryStubState: @unchecked Sendable {
    let expiredStatusCode: Int
    private let lock = NSLock()
    private var originHits = 0
    private var events: [String] = []

    init(expiredStatusCode: Int) {
        self.expiredStatusCode = expiredStatusCode
    }

    func nextOriginTarget() -> (url: URL, label: String) {
        lock.lock(); defer { lock.unlock() }
        originHits += 1
        if originHits == 1 {
            events.append("origin->302->cdn1")
            return (URL(string: "https://cdn1.cinema.test/expired.mkv")!, "cdn1")
        } else {
            events.append("origin->302->cdn2")
            return (URL(string: "https://cdn2.cinema.test/fresh.mkv")!, "cdn2")
        }
    }

    func record(_ event: String) {
        lock.lock(); defer { lock.unlock() }
        events.append(event)
    }

    func snapshotEvents() -> [String] {
        lock.lock(); defer { lock.unlock() }
        return events
    }
}

private final class RedirectExpiryStubProtocol: URLProtocol {
    static var activeState: RedirectExpiryStubState?

    override class func canInit(with request: URLRequest) -> Bool {
        request.url?.host?.hasSuffix(".cinema.test") == true
    }

    override class func canonicalRequest(for request: URLRequest) -> URLRequest { request }

    override func startLoading() {
        guard let state = Self.activeState, let url = request.url else {
            client?.urlProtocol(self, didFailWithError: URLError(.badURL))
            return
        }
        let rangeHeader = request.value(forHTTPHeaderField: "Range") ?? "bytes=0-1023"
        let host = url.host ?? ""

        if host == "origin.cinema.test" {
            let next = state.nextOriginTarget()
            let redirectResp = HTTPURLResponse(
                url: url, statusCode: 302, httpVersion: "HTTP/1.1",
                headerFields: ["Location": next.url.absoluteString]
            )!
            var nextReq = request
            nextReq.url = next.url
            client?.urlProtocol(self, wasRedirectedTo: nextReq, redirectResponse: redirectResp)
            return
        }

        if host == "cdn1.cinema.test" {
            if rangeHeader == "bytes=0-1023" {
                state.record("cdn1:206:0-1023")
                let resp = HTTPURLResponse(
                    url: url, statusCode: 206, httpVersion: "HTTP/1.1",
                    headerFields: ["Content-Range": "bytes 0-1023/2048", "Content-Length": "1024"]
                )!
                client?.urlProtocol(self, didReceive: resp, cacheStoragePolicy: .notAllowed)
                client?.urlProtocol(self, didLoad: Data(repeating: 0x11, count: 1024))
                client?.urlProtocolDidFinishLoading(self)
            } else {
                state.record("cdn1:\(state.expiredStatusCode):1024-2047")
                let resp = HTTPURLResponse(
                    url: url, statusCode: state.expiredStatusCode, httpVersion: "HTTP/1.1",
                    headerFields: ["Content-Length": "0"]
                )!
                client?.urlProtocol(self, didReceive: resp, cacheStoragePolicy: .notAllowed)
                client?.urlProtocolDidFinishLoading(self)
            }
            return
        }

        if host == "cdn2.cinema.test" {
            state.record("cdn2:206:1024-2047")
            let resp = HTTPURLResponse(
                url: url, statusCode: 206, httpVersion: "HTTP/1.1",
                headerFields: ["Content-Range": "bytes 1024-2047/2048", "Content-Length": "1024"]
            )!
            client?.urlProtocol(self, didReceive: resp, cacheStoragePolicy: .notAllowed)
            client?.urlProtocol(self, didLoad: Data(repeating: 0x22, count: 1024))
            client?.urlProtocolDidFinishLoading(self)
            return
        }

        client?.urlProtocol(self, didFailWithError: URLError(.fileDoesNotExist))
    }

    override func stopLoading() {}
}

private final class ColdStartDeepLinkStubProtocol: URLProtocol {
    override class func canInit(with request: URLRequest) -> Bool {
        request.url?.host == "stub.cinema.test"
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
            body = #"{"id":"cold-42","type":"Movie","name":"千与千寻","original":"Spirited Away","overview":"","genres":[],"progress":{"position":0,"percent":0,"played":false}}"#
        }
        let data = Data(body.utf8)
        let resp = HTTPURLResponse(
            url: url, statusCode: 200, httpVersion: "HTTP/1.1",
            headerFields: ["Content-Type": "application/json"]
        )!
        client?.urlProtocol(self, didReceive: resp, cacheStoragePolicy: .notAllowed)
        client?.urlProtocol(self, didLoad: data)
        client?.urlProtocolDidFinishLoading(self)
    }

    override func stopLoading() {}
}
