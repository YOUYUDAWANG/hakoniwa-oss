#if os(macOS)
import AppKit
import SwiftUI
import XCTest
@testable import Yinqi

@MainActor
final class MacStageTests: XCTestCase {
    func testWrappedWordHasOneContinuousHighlight() {
        // At half time a word split 3:1 is still on the first line.
        var sweep = LyricWordSweep(width: 120)
        let first = sweep.edge(progress: 0.5, runWidth: 90, characterCount: 8)
        let second = sweep.edge(progress: 0.5, runWidth: 30, characterCount: 8)
        XCTAssertGreaterThan(first.lowerBound, 0)
        XCTAssertLessThan(second.upperBound, 0)

        // At the wrap both sides of the break must have the same brightness.
        var even = LyricWordSweep(width: 120)
        let left = even.edge(progress: 0.5, runWidth: 60, characterCount: 8)
        let right = even.edge(progress: 0.5, runWidth: 60, characterCount: 8)
        XCTAssertEqual(left.lowerBound - 60, right.lowerBound, accuracy: 0.001)
        XCTAssertEqual(left.upperBound - 60, right.upperBound, accuracy: 0.001)
    }

    func testDuetKeepsPreviousVoiceLitWithoutDelayingTheNewAnchor() {
        let rows = [
            LyricDisplayItem(id: 0, startMS: 0, endMS: 1800,
                             kind: .line(text: "First", translation: nil, isCredit: false, duet: false, words: [])),
            LyricDisplayItem(id: 1, startMS: 1000, endMS: 2200,
                             kind: .line(text: "Second", translation: nil, isCredit: false, duet: true, words: []))
        ]
        let overlap = LyricModel.activeIndices(in: rows, atSeconds: 1.2, offsetSeconds: 0)
        XCTAssertEqual(overlap.primary, 1)
        XCTAssertEqual(overlap.active, [0, 1])
        XCTAssertEqual(LyricModel.activeIndices(in: rows, atSeconds: 1.9, offsetSeconds: 0).active, [1])
    }

    func testEscapePreservesUnderlyingNavigation() {
        let desktop = MacDesktopController()
        var stack: [MacDetailRoute] = [.artist(id: "artist"), .album(id: "album")]
        desktop.browsePanel = "队列"
        desktop.showsStage = true
        desktop.optionsOpen = true
        XCTAssertTrue(desktop.goBack(detailStack: &stack))
        XCTAssertFalse(desktop.optionsOpen)
        XCTAssertTrue(desktop.showsStage)
        XCTAssertTrue(desktop.goBack(detailStack: &stack))
        XCTAssertFalse(desktop.showsStage)
        XCTAssertEqual(desktop.browsePanel, "队列")
        XCTAssertTrue(desktop.goBack(detailStack: &stack))
        XCTAssertEqual(stack.count, 2)
        XCTAssertTrue(desktop.goBack(detailStack: &stack))
        XCTAssertEqual(stack, [.artist(id: "artist")])
        XCTAssertTrue(desktop.goBack(detailStack: &stack))
        XCTAssertFalse(desktop.goBack(detailStack: &stack))
    }

    #if DEBUG
    // The test process is not the foreground application. Don't steal focus for mouse input.
    private final class StageHost: NSHostingView<MacRootView> {
        override func acceptsFirstMouse(for event: NSEvent?) -> Bool { true }
    }

    func testPlaylistDetailAndWaitingRowsRenderAtDesktopSize() async throws {
        let store = YinqiStore(database: try LibraryDatabase(), enableNetworkMonitor: false)
        store.activateDemoData()
        let detailHost = NSHostingView(rootView: MacPlaylistDetailView(
            playlistID: "pl1",
            filter: "",
            store: store,
            onNavigate: { _ in },
            onDeleted: {}
        ))
        let rect = NSRect(x: -2600, y: 0, width: 1180, height: 780)
        let window = NSWindow(contentRect: rect, styleMask: [.titled], backing: .buffered, defer: false)
        window.contentView = detailHost
        window.orderFront(nil)
        defer {
            window.orderOut(nil)
            window.contentView = nil
        }
        try await Task.sleep(for: .milliseconds(350))

        let detailImage = try XCTUnwrap(detailHost.bitmapImageRepForCachingDisplay(in: detailHost.bounds))
        detailHost.cacheDisplay(in: detailHost.bounds, to: detailImage)
        XCTAssertGreaterThan(detailImage.pixelsWide, 1000)
        XCTAssertGreaterThan(detailImage.pixelsHigh, 700)

        let waitingItems = [
            PlaylistWaitingItem(id: 1, title: "夜に駆ける", artist: "YOASOBI", status: "waiting", message: "正在匹配无损源", since: nil),
            PlaylistWaitingItem(id: 2, title: "春を告げる", artist: "yama", status: "failed", message: "找不到可用源", since: nil)
        ]
        let waitingHost = NSHostingView(rootView:
            MacPlaylistWaitingSection(items: waitingItems, cancelingIDs: []) { _ in }
                .padding(28)
                .frame(width: 760)
                .background(YinqiTheme.canvas)
        )
        window.contentView = waitingHost
        window.setContentSize(NSSize(width: 820, height: 240))
        try await Task.sleep(for: .milliseconds(220))
        let waitingImage = try XCTUnwrap(waitingHost.bitmapImageRepForCachingDisplay(in: waitingHost.bounds))
        waitingHost.cacheDisplay(in: waitingHost.bounds, to: waitingImage)
        XCTAssertGreaterThan(waitingImage.pixelsWide, 700)
        XCTAssertGreaterThan(waitingImage.pixelsHigh, 120)

        if let directory = ProcessInfo.processInfo.environment["TEST_RUNNER_YINQI_PLAYLIST_SHOT_DIR"]
            ?? ProcessInfo.processInfo.environment["YINQI_PLAYLIST_SHOT_DIR"] {
            try XCTUnwrap(detailImage.representation(using: .png, properties: [:]))
                .write(to: URL(fileURLWithPath: directory).appendingPathComponent("playlist-detail.png"))
            try XCTUnwrap(waitingImage.representation(using: .png, properties: [:]))
                .write(to: URL(fileURLWithPath: directory).appendingPathComponent("playlist-waiting.png"))
        }
    }

    func testSearchViewRendersLocalAndOnlineGroupsAtDesktopSize() async throws {
        let store = YinqiStore(database: try LibraryDatabase(), enableNetworkMonitor: false)
        store.activateDemoData()

        let window = NSWindow(
            contentRect: NSRect(x: -2600, y: 0, width: 1180, height: 780),
            styleMask: [.titled], backing: .buffered, defer: false
        )
        window.orderFront(nil)
        defer {
            window.orderOut(nil)
            window.contentView = nil
        }

        func render<V: View>(_ view: V, width: CGFloat = 1180, height: CGFloat = 780) async throws -> NSBitmapImageRep {
            let host = NSHostingView(rootView: view.frame(width: width, height: height))
            window.contentView = host
            window.setContentSize(NSSize(width: width, height: height))
            try await Task.sleep(for: .milliseconds(320))
            let image = try XCTUnwrap(host.bitmapImageRepForCachingDisplay(in: host.bounds))
            host.cacheDisplay(in: host.bounds, to: image)
            window.contentView = nil
            return image
        }

        // 1. 本地搜索：歌曲 / 专辑 / 艺人 / 歌单四组。
        let localQuery = Binding(get: { "花" }, set: { _ in })
        let libraryDomain = Binding(get: { "library" }, set: { _ in })
        let localImage = try await render(MacSearchView(
            query: localQuery, domain: libraryDomain, focusToken: 0,
            store: store, searchState: MacSearchState(), onNavigate: { _ in }
        ))
        XCTAssertGreaterThan(localImage.pixelsWide, 1000)

        // 2. 全网搜索：四类分组 + 来源徽标 + 部分来源失败警告条。
        let searchState = MacSearchState()
        searchState.onlineTracks = Array(store.database.searchLocal(query: "花").songs.prefix(3))
        searchState.onlineArtists = [OnlineCard(id: "oa1", title: "YOASOBI", provider: "netease", sourceLabel: "网易云")]
        searchState.onlineAlbums = [OnlineCard(id: "ob1", title: "THE BOOK", artist: "YOASOBI", provider: "qq", sourceLabel: "QQ音乐")]
        searchState.onlinePlaylists = [OnlineCard(id: "op1", title: "夜に駆ける电台", provider: "kuwo", sourceLabel: "酷我", songCount: 30)]
        searchState.warnings = ["youtube 超时"]
        searchState.onlineState = .complete
        searchState.searchedOnlineFor = "夜に駆ける"
        searchState.lastOnlineQuery = "夜に駆ける"
        let onlineQuery = Binding(get: { "夜に駆ける" }, set: { _ in })
        let onlineDomain = Binding(get: { "online" }, set: { _ in })
        let onlineImage = try await render(MacSearchView(
            query: onlineQuery, domain: onlineDomain, focusToken: 0,
            store: store, searchState: searchState, onNavigate: { _ in }
        ))
        XCTAssertGreaterThan(onlineImage.pixelsWide, 1000)

        // 2.5 只命中歌单：详情入口必须出现在结果里。
        let playlistQuery = Binding(get: { "深夜" }, set: { _ in })
        let playlistOnlyImage = try await render(MacSearchView(
            query: playlistQuery, domain: libraryDomain, focusToken: 0,
            store: store, searchState: MacSearchState(), onNavigate: { _ in }
        ))
        XCTAssertGreaterThan(playlistOnlyImage.pixelsWide, 1000)

        // 3. 空查询 + 最近搜索 pills。
        store.recordSearchQuery("夜に駆ける")
        store.recordSearchQuery("花譜")
        let emptyQuery = Binding(get: { "" }, set: { _ in })
        let emptyImage = try await render(MacSearchView(
            query: emptyQuery, domain: libraryDomain, focusToken: 0,
            store: store, searchState: MacSearchState(), onNavigate: { _ in }
        ))
        XCTAssertGreaterThan(emptyImage.pixelsWide, 1000)

        // 最近播放页签：演示数据自带播放足迹。
        let historyHost = NSHostingView(rootView:
            MacQueueListBody(store: store, onNavigate: { _ in }, onDark: false, initialTab: .history)
                .frame(width: 300, height: 560)
                .background(YinqiTheme.canvas)
        )
        window.contentView = historyHost
        window.setContentSize(NSSize(width: 320, height: 600))
        try await Task.sleep(for: .milliseconds(320))
        let historyImage = try XCTUnwrap(historyHost.bitmapImageRepForCachingDisplay(in: historyHost.bounds))
        historyHost.cacheDisplay(in: historyHost.bounds, to: historyImage)

        if let directory = ProcessInfo.processInfo.environment["TEST_RUNNER_YINQI_SEARCH_SHOT_DIR"]
            ?? ProcessInfo.processInfo.environment["YINQI_SEARCH_SHOT_DIR"] {
            try XCTUnwrap(localImage.representation(using: .png, properties: [:]))
                .write(to: URL(fileURLWithPath: directory).appendingPathComponent("search-local.png"))
            try XCTUnwrap(onlineImage.representation(using: .png, properties: [:]))
                .write(to: URL(fileURLWithPath: directory).appendingPathComponent("search-online.png"))
            try XCTUnwrap(playlistOnlyImage.representation(using: .png, properties: [:]))
                .write(to: URL(fileURLWithPath: directory).appendingPathComponent("search-playlist-only.png"))
            try XCTUnwrap(emptyImage.representation(using: .png, properties: [:]))
                .write(to: URL(fileURLWithPath: directory).appendingPathComponent("search-empty.png"))
        }
    }

    func testIngestJobsViewRendersActiveFailedAndCompletedSections() async throws {
        let store = YinqiStore(database: try LibraryDatabase(), enableNetworkMonitor: false)
        store.activateDemoData()
        store.ingestJobs = try [
            JSONDecoder().decode(IngestJob.self, from: Data(#"{"id":"j1","ref":"netease:1","title":"夜に駆ける","artist":"YOASOBI","status":"processing","source":"netease"}"#.utf8)),
            JSONDecoder().decode(IngestJob.self, from: Data(#"{"id":"j2","batch":"b","key":"qq:2","title":"春を告げる","artist":"yama","status":"failed","source":"qq","detail":"找不到可用源"}"#.utf8)),
            JSONDecoder().decode(IngestJob.self, from: Data(#"{"id":"j3","ref":"kuwo:3","title":"花に亡霊","artist":"ヨルシカ","status":"complete","libraryId":"missing","source":"kuwo"}"#.utf8))
        ]
        let host = NSHostingView(rootView: MacIngestJobsView(store: store, onNavigate: { _ in }).frame(width: 1180, height: 780))
        let window = NSWindow(contentRect: NSRect(x: -2600, y: 0, width: 1180, height: 780), styleMask: [.titled], backing: .buffered, defer: false)
        window.contentView = host
        window.orderFront(nil)
        defer {
            window.orderOut(nil)
            window.contentView = nil
        }
        try await Task.sleep(for: .milliseconds(320))
        let image = try XCTUnwrap(host.bitmapImageRepForCachingDisplay(in: host.bounds))
        host.cacheDisplay(in: host.bounds, to: image)
        XCTAssertGreaterThan(image.pixelsWide, 1000)
        // 最近播放页签：演示数据自带播放足迹。
        let historyHost = NSHostingView(rootView:
            MacQueueListBody(store: store, onNavigate: { _ in }, onDark: false, initialTab: .history)
                .frame(width: 300, height: 560)
                .background(YinqiTheme.canvas)
        )
        window.contentView = historyHost
        window.setContentSize(NSSize(width: 320, height: 600))
        try await Task.sleep(for: .milliseconds(320))
        let historyImage = try XCTUnwrap(historyHost.bitmapImageRepForCachingDisplay(in: historyHost.bounds))
        historyHost.cacheDisplay(in: historyHost.bounds, to: historyImage)

        if let directory = ProcessInfo.processInfo.environment["TEST_RUNNER_YINQI_SEARCH_SHOT_DIR"]
            ?? ProcessInfo.processInfo.environment["YINQI_SEARCH_SHOT_DIR"] {
            try XCTUnwrap(image.representation(using: .png, properties: [:]))
                .write(to: URL(fileURLWithPath: directory).appendingPathComponent("ingest-jobs.png"))
        }
    }

    func testDownloadsViewRendersFailureSectionWithRetry() async throws {
        let store = YinqiStore(database: try LibraryDatabase(), enableNetworkMonitor: false)
        store.activateDemoData()
        let songs = store.database.searchLocal(query: "花").songs
        store.cache.injectFailedDownloadsForTesting(songs.prefix(2).map { DownloadTaskState(song: $0, tier: .pinned, isFailed: true) })
        let host = NSHostingView(rootView: MacDownloadsView(filter: "", store: store, onNavigate: { _ in }).frame(width: 1180, height: 780))
        let window = NSWindow(contentRect: NSRect(x: -2600, y: 0, width: 1180, height: 780), styleMask: [.titled], backing: .buffered, defer: false)
        window.contentView = host
        window.orderFront(nil)
        defer {
            window.orderOut(nil)
            window.contentView = nil
        }
        try await Task.sleep(for: .milliseconds(320))
        let image = try XCTUnwrap(host.bitmapImageRepForCachingDisplay(in: host.bounds))
        host.cacheDisplay(in: host.bounds, to: image)
        XCTAssertGreaterThan(image.pixelsWide, 1000)
        // 最近播放页签：演示数据自带播放足迹。
        let historyHost = NSHostingView(rootView:
            MacQueueListBody(store: store, onNavigate: { _ in }, onDark: false, initialTab: .history)
                .frame(width: 300, height: 560)
                .background(YinqiTheme.canvas)
        )
        window.contentView = historyHost
        window.setContentSize(NSSize(width: 320, height: 600))
        try await Task.sleep(for: .milliseconds(320))
        let historyImage = try XCTUnwrap(historyHost.bitmapImageRepForCachingDisplay(in: historyHost.bounds))
        historyHost.cacheDisplay(in: historyHost.bounds, to: historyImage)

        if let directory = ProcessInfo.processInfo.environment["TEST_RUNNER_YINQI_SEARCH_SHOT_DIR"]
            ?? ProcessInfo.processInfo.environment["YINQI_SEARCH_SHOT_DIR"] {
            try XCTUnwrap(image.representation(using: .png, properties: [:]))
                .write(to: URL(fileURLWithPath: directory).appendingPathComponent("downloads-failed.png"))
        }
    }

    func testQueuePanelAndSleepTimerRenderAtDesktopSize() async throws {
        let store = YinqiStore(database: try LibraryDatabase(), enableNetworkMonitor: false)
        store.activateDemoData()
        defer { store.player.pause() }
        let songs = store.database.searchLocal(query: "").songs.isEmpty
            ? store.database.allSongs()
            : store.database.allSongs()
        XCTAssertGreaterThan(songs.count, 3)

        // 队列：已播 / 当前 / 待播三段 + 头部动作。
        store.player.replaceQueue(songs, at: 1)
        let queueHost = NSHostingView(rootView:
            MacQueueListBody(store: store, onNavigate: { _ in }, onDark: false)
                .frame(width: 300, height: 560)
                .background(YinqiTheme.canvas)
        )
        let window = NSWindow(contentRect: NSRect(x: -2600, y: 0, width: 320, height: 600), styleMask: [.titled], backing: .buffered, defer: false)
        window.contentView = queueHost
        window.orderFront(nil)
        defer {
            window.orderOut(nil)
            window.contentView = nil
        }
        try await Task.sleep(for: .milliseconds(320))
        let queueImage = try XCTUnwrap(queueHost.bitmapImageRepForCachingDisplay(in: queueHost.bounds))
        queueHost.cacheDisplay(in: queueHost.bounds, to: queueImage)

        // 睡眠定时：未设置态。
        let idleHost = NSHostingView(rootView:
            MacSleepTimerSection(store: store)
                .padding(18)
                .frame(width: 210)
                .background(Color(white: 0.16))
        )
        window.contentView = idleHost
        window.setContentSize(NSSize(width: 240, height: 150))
        try await Task.sleep(for: .milliseconds(250))
        let idleImage = try XCTUnwrap(idleHost.bitmapImageRepForCachingDisplay(in: idleHost.bounds))
        idleHost.cacheDisplay(in: idleHost.bounds, to: idleImage)

        // 睡眠定时：已设置 30 分钟态。
        store.player.setSleepTimer(minutes: 30)
        try await Task.sleep(for: .milliseconds(250))
        let activeHost = NSHostingView(rootView:
            MacSleepTimerSection(store: store)
                .padding(18)
                .frame(width: 210)
                .background(Color(white: 0.16))
        )
        window.contentView = activeHost
        try await Task.sleep(for: .milliseconds(250))
        let activeImage = try XCTUnwrap(activeHost.bitmapImageRepForCachingDisplay(in: activeHost.bounds))
        activeHost.cacheDisplay(in: activeHost.bounds, to: activeImage)
        store.player.clearSleepTimer()

        // 最近播放页签：演示数据自带播放足迹。
        let historyHost = NSHostingView(rootView:
            MacQueueListBody(store: store, onNavigate: { _ in }, onDark: false, initialTab: .history)
                .frame(width: 300, height: 560)
                .background(YinqiTheme.canvas)
        )
        window.contentView = historyHost
        window.setContentSize(NSSize(width: 320, height: 600))
        try await Task.sleep(for: .milliseconds(320))
        let historyImage = try XCTUnwrap(historyHost.bitmapImageRepForCachingDisplay(in: historyHost.bounds))
        historyHost.cacheDisplay(in: historyHost.bounds, to: historyImage)

        if let directory = ProcessInfo.processInfo.environment["TEST_RUNNER_YINQI_SEARCH_SHOT_DIR"]
            ?? ProcessInfo.processInfo.environment["YINQI_SEARCH_SHOT_DIR"] {
            try XCTUnwrap(queueImage.representation(using: .png, properties: [:]))
                .write(to: URL(fileURLWithPath: directory).appendingPathComponent("queue-panel.png"))
            try XCTUnwrap(idleImage.representation(using: .png, properties: [:]))
                .write(to: URL(fileURLWithPath: directory).appendingPathComponent("sleep-idle.png"))
            try XCTUnwrap(activeImage.representation(using: .png, properties: [:]))
                .write(to: URL(fileURLWithPath: directory).appendingPathComponent("sleep-active.png"))
            try XCTUnwrap(historyImage.representation(using: .png, properties: [:]))
                .write(to: URL(fileURLWithPath: directory).appendingPathComponent("queue-history.png"))
        }
    }

    func testLyricPostcardRendersOnMac() throws {
        // 桌面保存面板前的核心产物：1080×1920 明信片位图，无曲绘时退到调色板渐变。
        let plain = LyricPostcardRenderer.render(
            lyric: "花に嵐の喩えもあるさ",
            translation: "花儿也难免遭遇风雨",
            title: "花鳥風月",
            artist: "SEKAI NO OWARI",
            backdrop: nil,
            palette: .fallback
        )
        let image = try XCTUnwrap(plain)
        XCTAssertEqual(image.size.width, 540, accuracy: 2)
        XCTAssertEqual(image.size.height, 960, accuracy: 2)
        guard let tiff = image.tiffRepresentation,
              let bitmap = NSBitmapImageRep(data: tiff),
              let png = bitmap.representation(using: .png, properties: [:]) else {
            XCTFail("postcard png encoding failed")
            return
        }
        XCTAssertGreaterThan(png.count, 20_000, "纯色空图说明渲染没出内容")
        if let directory = ProcessInfo.processInfo.environment["TEST_RUNNER_YINQI_SEARCH_SHOT_DIR"]
            ?? ProcessInfo.processInfo.environment["YINQI_SEARCH_SHOT_DIR"] {
            try png.write(to: URL(fileURLWithPath: directory).appendingPathComponent("lyric-postcard.png"))
        }
    }

    func testSongSortOrdersAndSelectionBarRender() async throws {
        // 排序语义：艺人→专辑→音轨号次序；常听在前把喜欢和播放量排前。
        func song(_ title: String, _ artist: String, _ album: String, _ track: Int, _ plays: Int, _ starred: Bool = false) -> Song {
            Song(id: title, title: title, artist: artist, album: album, duration: 100, suffix: nil, bitRate: nil,
                 coverArt: nil, artistId: nil, albumId: nil, track: track, year: nil, starred: starred, size: nil, playCount: plays)
        }
        let input = [
            song("b", "bbb", "y", 2, 1),
            song("a", "aaa", "x", 1, 9),
            song("c", "aaa", "x", 2, 0, true),
        ]
        XCTAssertEqual(MacSongSort.artist.apply(to: input).map(\.title), ["a", "c", "b"])
        XCTAssertEqual(MacSongSort.mostPlayed.apply(to: input).first?.title, "c")
        XCTAssertEqual(MacSongSort.album.apply(to: input).map(\.title), ["a", "c", "b"])

        // 选区操作条渲染：数量、待播、加歌单、离线下载、取消。
        let store = YinqiStore(database: try LibraryDatabase(), enableNetworkMonitor: false)
        store.activateDemoData()
        defer { store.player.pause() }
        let songs = store.database.allSongs()
        let bar = MacBatchSelectionBar(
            selection: Set(songs.prefix(3).map(\.id)),
            songs: songs,
            store: store,
            onClear: {}
        )
        let host = NSHostingView(rootView: bar.padding(14).frame(width: 520).background(YinqiTheme.canvas))
        let window = NSWindow(contentRect: NSRect(x: -2600, y: 0, width: 560, height: 90), styleMask: [.titled], backing: .buffered, defer: false)
        window.contentView = host
        window.orderFront(nil)
        defer {
            window.orderOut(nil)
            window.contentView = nil
        }
        try await Task.sleep(for: .milliseconds(280))
        let image = try XCTUnwrap(host.bitmapImageRepForCachingDisplay(in: host.bounds))
        host.cacheDisplay(in: host.bounds, to: image)
        if let directory = ProcessInfo.processInfo.environment["TEST_RUNNER_YINQI_SEARCH_SHOT_DIR"]
            ?? ProcessInfo.processInfo.environment["YINQI_SEARCH_SHOT_DIR"] {
            try XCTUnwrap(image.representation(using: .png, properties: [:]))
                .write(to: URL(fileURLWithPath: directory).appendingPathComponent("batch-selection-bar.png"))
        }

        // 截断提示：totalCount 大于行数时页面底部明示。
        let page = MacSongListPage(
            title: "歌曲", songs: Array(songs.prefix(3)), store: store, playSource: "library",
            onNavigate: { _ in }, totalCount: songs.count + 5000
        )
        let pageHost = NSHostingView(rootView: page.frame(width: 760, height: 560))
        window.contentView = pageHost
        window.setContentSize(NSSize(width: 780, height: 600))
        try await Task.sleep(for: .milliseconds(350))
        let pageImage = try XCTUnwrap(pageHost.bitmapImageRepForCachingDisplay(in: pageHost.bounds))
        pageHost.cacheDisplay(in: pageHost.bounds, to: pageImage)
        if let directory = ProcessInfo.processInfo.environment["TEST_RUNNER_YINQI_SEARCH_SHOT_DIR"]
            ?? ProcessInfo.processInfo.environment["YINQI_SEARCH_SHOT_DIR"] {
            try XCTUnwrap(pageImage.representation(using: .png, properties: [:]))
                .write(to: URL(fileURLWithPath: directory).appendingPathComponent("songs-page-sort-truncation.png"))
        }
    }

    func testArtistDetailRendersLocalSections() async throws {
        let store = YinqiStore(database: try LibraryDatabase(), enableNetworkMonitor: false)
        store.activateDemoData()
        defer { store.player.pause() }
        let artists = store.database.artists()
        let artist = try XCTUnwrap(artists.first)
        let host = NSHostingView(rootView:
            MacArtistDetailView(artistID: artist.id, filter: "", store: store, onNavigate: { _ in })
                .frame(width: 900, height: 700)
        )
        let window = NSWindow(contentRect: NSRect(x: -2600, y: 0, width: 920, height: 720), styleMask: [.titled], backing: .buffered, defer: false)
        window.contentView = host
        window.orderFront(nil)
        defer {
            window.orderOut(nil)
            window.contentView = nil
        }
        try await Task.sleep(for: .milliseconds(400))
        let image = try XCTUnwrap(host.bitmapImageRepForCachingDisplay(in: host.bounds))
        host.cacheDisplay(in: host.bounds, to: image)
        if let directory = ProcessInfo.processInfo.environment["TEST_RUNNER_YINQI_SEARCH_SHOT_DIR"]
            ?? ProcessInfo.processInfo.environment["YINQI_SEARCH_SHOT_DIR"] {
            try XCTUnwrap(image.representation(using: .png, properties: [:]))
                .write(to: URL(fileURLWithPath: directory).appendingPathComponent("artist-detail.png"))
        }
    }

    func testSongMemoryPanelRendersSections() async throws {
        let store = YinqiStore(database: try LibraryDatabase(), enableNetworkMonitor: false)
        store.activateDemoData()
        defer { store.player.pause() }
        let song = try XCTUnwrap(store.database.allSongs().first)
        // 演示模式下记笔记会写入本地记忆，驱动足迹/语录区块真实渲染。
        let saved = await store.saveSongMemoryNote(for: song, quote: "黄昏骑车回家时循环了一路")
        XCTAssertTrue(saved)
        let host = NSHostingView(rootView: MacSongMemoryPanel(song: song, store: store))
        let window = NSWindow(contentRect: NSRect(x: -2600, y: 0, width: 480, height: 560), styleMask: [.titled], backing: .buffered, defer: false)
        window.contentView = host
        window.orderFront(nil)
        defer {
            window.orderOut(nil)
            window.contentView = nil
        }
        try await Task.sleep(for: .milliseconds(320))
        let image = try XCTUnwrap(host.bitmapImageRepForCachingDisplay(in: host.bounds))
        host.cacheDisplay(in: host.bounds, to: image)
        if let directory = ProcessInfo.processInfo.environment["TEST_RUNNER_YINQI_SEARCH_SHOT_DIR"]
            ?? ProcessInfo.processInfo.environment["YINQI_SEARCH_SHOT_DIR"] {
            try XCTUnwrap(image.representation(using: .png, properties: [:]))
                .write(to: URL(fileURLWithPath: directory).appendingPathComponent("song-memory-panel.png"))
        }
    }

    func testHomeRendersModulesInSavedOrder() async throws {
        let store = YinqiStore(database: try LibraryDatabase(), enableNetworkMonitor: false)
        store.activateDemoData()
        defer { store.player.pause() }
        // 模块编辑语义：移动、开关、重置都持久化且可还原。
        XCTAssertEqual(store.homeModules.map(\.kind), HomeModuleKind.defaultPrefs.map(\.kind))
        store.moveHomeModules(from: IndexSet(integer: 0), to: 3)
        XCTAssertEqual(store.homeModules[0].kind, .recentSongs)
        store.toggleHomeModule(.neteaseDaily)
        XCTAssertFalse(store.homeModules.first { $0.kind == .neteaseDaily }!.enabled)
        store.resetHomeModules()
        XCTAssertEqual(store.homeModules.map(\.kind), HomeModuleKind.defaultPrefs.map(\.kind))
        XCTAssertTrue(store.homeModules.allSatisfy(\.enabled))

        let host = NSHostingView(rootView:
            MacListenHomeView(store: store, onNavigate: { _ in })
                .frame(width: 980, height: 900)
        )
        let window = NSWindow(contentRect: NSRect(x: -2600, y: 0, width: 1000, height: 920), styleMask: [.titled], backing: .buffered, defer: false)
        window.contentView = host
        window.orderFront(nil)
        defer {
            window.orderOut(nil)
            window.contentView = nil
        }
        try await Task.sleep(for: .milliseconds(420))
        let image = try XCTUnwrap(host.bitmapImageRepForCachingDisplay(in: host.bounds))
        host.cacheDisplay(in: host.bounds, to: image)
        if let directory = ProcessInfo.processInfo.environment["TEST_RUNNER_YINQI_SEARCH_SHOT_DIR"]
            ?? ProcessInfo.processInfo.environment["YINQI_SEARCH_SHOT_DIR"] {
            try XCTUnwrap(image.representation(using: .png, properties: [:]))
                .write(to: URL(fileURLWithPath: directory).appendingPathComponent("home-modules.png"))
        }
    }

    func testDiscoveryPlaybackAndAccountChanges() async throws {
        let store = YinqiStore(database: try LibraryDatabase(), enableNetworkMonitor: false)
        store.activateDemoData()
        defer { store.player.pause() }
        let player = store.player
        let revision = player.playbackRevision
        let delayed = Task { @MainActor in
            await Task.yield()
            if player.playbackRevision == revision { player.replaceQueue([], at: 0) }
        }
        let choice = try XCTUnwrap(store.recentSongs.first ?? player.current)
        player.replaceQueue([choice], at: 0)
        await delayed.value
        XCTAssertEqual(player.current?.id, choice.id)
        for (raw, label) in [
            (#"{"available":true,"accounts":{"netease":{"loggedIn":false}}}"#, "网易云未登录"),
            (#"{"available":true,"accounts":{"netease":{"loggedIn":true}},"daily":{"requiresLogin":"netease"}}"#, "网易云需要重新登录"),
            (#"{"available":true,"accounts":{"netease":{"error":"timeout"}}}"#, "网易云暂不可用")
        ] {
            XCTAssertEqual(try JSONDecoder().decode(OnlineHomeResponse.self, from: Data(raw.utf8)).macAccountLabel, label)
        }
        try await capture(MacDiscoverView(store: store, onNavigate: { _ in }), "discovery")
        try await capture(MacListeningHistory(store: store), "history")
    }

    func testArtStageSelectionAndEscape() async throws {
        let store = YinqiStore(database: try LibraryDatabase(), enableNetworkMonitor: false)
        store.activateDemoData()
        defer { store.player.pause() }
        let song = try XCTUnwrap(store.player.current)
        let desktop = MacDesktopController()
        desktop.stagePanel = "歌词"
        desktop.showsStage = true
        desktop.stagePanel = "曲绘"
        desktop.artOnly = true
        var stack: [MacDetailRoute] = []
        XCTAssertTrue(desktop.goBack(detailStack: &stack))
        XCTAssertTrue(desktop.showsStage)
        XCTAssertFalse(desktop.artOnly)
        XCTAssertNil(MacArtStage.advance(nil, by: 1, in: []))
        XCTAssertEqual(MacArtStage.advance(12, by: -1, in: [12, 43]), 43)
        XCTAssertEqual(MacArtStage.advance(43, by: 1, in: [12, 43]), 12)
        let gallery = store.demoAllGalleryItems
        store.currentSongArtSongID = song.id
        store.currentPortraitSongArtImages = gallery.filter(\.isPortrait).map(\.asSongArtImage)
        store.currentLandscapeSongArtImages = []
        XCTAssertFalse(store.currentPortraitSongArtImages.isEmpty)
        try await capture(MacArtStage(store: store, desktop: desktop, song: song).environment(\.colorScheme, .dark), "art-portrait")
        let file = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString + ".png")
        defer { try? FileManager.default.removeItem(at: file) }
        let landscape = PlatformGraphics.renderImage(size: CGSize(width: 1600, height: 900)) { cg in
            cg.setFillColor(NSColor.systemIndigo.cgColor)
            cg.fill(CGRect(x: 0, y: 0, width: 1600, height: 900))
            cg.setFillColor(NSColor.systemOrange.cgColor)
            cg.fillEllipse(in: CGRect(x: 470, y: 320, width: 190, height: 190))
        }
        try XCTUnwrap(landscape.pngDataCompat()).write(to: file)
        store.currentLandscapeSongArtImages = [SongArtImage(imageId: 876, url: file.absoluteString, width: 1600, height: 900)]
        try await capture(MacArtStage(store: store, desktop: desktop, song: song).environment(\.colorScheme, .dark), "art-mixed")
    }

    func testGalleryFiltersAndRestores() async throws {
        let store = YinqiStore(database: try LibraryDatabase(), enableNetworkMonitor: false)
        store.activateDemoData()
        defer { store.player.pause() }
        await store.loadSongArtGalleryFiltered()
        let item = try XCTUnwrap(store.songArtGallery.first)
        store.updateSongArtRating(imageID: item.id, rating: 5, songID: item.songId)
        await store.loadSongArtGalleryFiltered(filter: "starred")
        XCTAssertTrue(store.songArtGallery.contains { $0.id == item.id })
        let archived = await store.archiveSongArtImage(imageID: item.id, archived: true, songID: item.songId)
        XCTAssertTrue(archived)
        await store.loadSongArtGalleryFiltered(filter: "archived")
        XCTAssertTrue(store.songArtGallery.contains { $0.id == item.id })
        _ = await store.archiveSongArtImage(imageID: item.id, archived: false, songID: item.songId)
        await store.loadSongArtGalleryFiltered()
        XCTAssertTrue(store.songArtGallery.contains { $0.id == item.id })
        try await capture(MacArtGallery(store: store), "gallery")
        try await capture(MacArtPreview(store: store, initial: item), "preview")
    }

    func testStudioQueueAndCancellation() async throws {
        let store = YinqiStore(database: try LibraryDatabase(), enableNetworkMonitor: false)
        store.activateDemoData()
        defer { store.player.pause() }
        let song = try XCTUnwrap(store.player.current)
        let ok = await store.submitCreatorDraw(for: song, mode: .single, shotChips: [.wide], preset: .desktop3x2)
        XCTAssertTrue(ok)
        let job = try XCTUnwrap(store.optimisticQueueItemsBySong[song.id]?.first)
        XCTAssertEqual(job.orientation, "landscape")
        let cancelled = await store.cancelSongArtQueueItem(job)
        XCTAssertTrue(cancelled)
        XCTAssertFalse(store.optimisticQueueItemsBySong[song.id]?.contains(job) == true)
        store.isDrawingSongArt = true
        let duplicate = await store.submitCreatorDraw(for: song, mode: .single, preset: .desktop3x2)
        XCTAssertFalse(duplicate)
        store.isDrawingSongArt = false
        try await capture(MacArtStudio(store: store, song: song), "studio")
    }

    func testLandscapeStoryDirectionAndFallback() async throws {
        let store = YinqiStore(database: try LibraryDatabase(), enableNetworkMonitor: false)
        store.activateDemoData()
        defer { store.player.pause() }
        let song = try XCTUnwrap(store.player.current)
        store.currentSongArtSongID = song.id
        let direction = MacArtStudio.direction(.closeup, focus: "动作", note: "黄昏")
        let payload = MusicHTTP.makeStoryCreatePayload(song: song, orientation: "landscape", note: direction)
        XCTAssertEqual(payload["orientation"] as? String, "landscape")
        let note = try XCTUnwrap(payload["note"] as? String)
        XCTAssertTrue(note.contains("近景") && note.contains("动作"))
        let submitted = await store.createSongArtStory(for: song, narrativeMode: .film, note: direction, orientation: .landscape)
        let story = try XCTUnwrap(submitted)
        XCTAssertEqual(store.activeStory(forLandscape: true)?.id, story.id)
        XCTAssertNil(store.activeStory(forLandscape: false))
        XCTAssertTrue(story.userNote.contains(direction))
        let first = try XCTUnwrap(story.sortedScenes.first)
        let lastReady = try XCTUnwrap(story.sortedScenes.last(where: \.isReady))
        XCTAssertEqual(store.pickStoryFrame(in: story, atTimeMs: -10)?.id, first.id)
        XCTAssertEqual(store.pickStoryFrame(in: story, atTimeMs: Int.max)?.id, first.id)
        XCTAssertEqual(store.pickStoryFrame(in: story, atTimeMs: 0, manualPinSceneNo: lastReady.sceneNo)?.id, lastReady.id)
        XCTAssertNotNil(store.nextReadySceneURL(in: story, after: first.sceneNo))
        let branch = await store.branchStory(story, fromScene: first.sceneNo, note: direction)
        XCTAssertEqual(branch?.parentStoryId, story.id)
        XCTAssertTrue(store.currentLandscapeStories.contains { $0.id == story.id })
        try await capture(MacArtStage(store: store, desktop: MacDesktopController(), song: song).environment(\.colorScheme, .dark), "story")
    }

    func testHandoffWindowWithDuplicatesAndPausedPosition() async throws {
        let store = YinqiStore(database: try LibraryDatabase(), enableNetworkMonitor: false)
        store.activateDemoData()
        defer { store.player.pause() }
        let song = try XCTUnwrap(store.player.current)
        let songs = Array(repeating: song, count: 250)
        for (device, index, status) in [("Mac", 179, "paused"), ("iPhone", 241, "playing")] {
            let window = MusicHTTP.handoffWindow(queue: songs, queueIndex: index)
            let payload = HandoffPayload(device: device, song: song, queue: window.songs, queueIndex: window.index,
                position: 47, duration: 200, status: status, repeat: "all", updatedAt: nil)
            let decoded = try JSONDecoder().decode(HandoffPayload.self, from: JSONEncoder().encode(payload))
            store.player.restoreFromHandoff(decoded, play: decoded.status == "playing")
            XCTAssertEqual(store.player.wantsPlayback, status == "playing")
            XCTAssertEqual(store.player.queue.index, window.index)
            XCTAssertEqual(store.player.queue.songs.count, 120)
            XCTAssertEqual(store.player.position, 47, accuracy: 0.2)
        }
    }

    private func capture<V: View>(_ view: V, _ name: String, size: CGSize = CGSize(width: 980, height: 900)) async throws {
        let host = NSHostingView(rootView:
            view
                .background(Color(nsColor: .windowBackgroundColor))
                .frame(width: size.width, height: size.height)
        )
        let window = NSWindow(
            contentRect: NSRect(x: -2600, y: 0, width: size.width + 20, height: size.height + 20),
            styleMask: [.titled],
            backing: .buffered,
            defer: false
        )
        window.contentView = host
        window.orderFront(nil)
        defer {
            window.orderOut(nil)
            window.contentView = nil
        }
        try await Task.sleep(for: .milliseconds(420))
        let image = try XCTUnwrap(host.bitmapImageRepForCachingDisplay(in: host.bounds))
        host.cacheDisplay(in: host.bounds, to: image)
        if let directory = ProcessInfo.processInfo.environment["TEST_RUNNER_YINQI_SEARCH_SHOT_DIR"]
            ?? ProcessInfo.processInfo.environment["YINQI_SEARCH_SHOT_DIR"] {
            try XCTUnwrap(image.representation(using: .png, properties: [:]))
                .write(to: URL(fileURLWithPath: directory).appendingPathComponent(name + ".png"))
        }
    }

    private final class FrameProbe: NSObject {
        var timestamps: [Double] = []
        @objc func tick(_ link: CADisplayLink) { timestamps.append(CACurrentMediaTime()) }
    }

    func testStageControlsAndDownwardDrag() async throws {
        let store = YinqiStore(database: try LibraryDatabase(), enableNetworkMonitor: false)
        store.player.beginTemporaryQueue()
        store.activateDemoData()
        let desktop = MacDesktopController()
        desktop.stagePanel = "歌词"
        desktop.showsStage = true
        let host = StageHost(rootView: MacRootView(store: store, desktop: desktop))
        let rect = NSRect(x: -2400, y: 0, width: 1180, height: 780)
        let window = NSWindow(contentRect: rect, styleMask: [.titled, .fullSizeContentView], backing: .buffered, defer: false)
        window.titleVisibility = .hidden
        window.titlebarAppearsTransparent = true
        window.contentView = host
        window.orderFront(nil)
        defer { store.player.pause(); window.orderOut(nil); window.contentView = nil }
        try await Task.sleep(for: .milliseconds(600))
        func mouse(_ type: NSEvent.EventType, _ x: CGFloat, _ y: CGFloat) throws {
            let event = try XCTUnwrap(NSEvent.mouseEvent(with: type, location: NSPoint(x: x, y: y),
                modifierFlags: [], timestamp: ProcessInfo.processInfo.systemUptime,
                windowNumber: window.windowNumber, context: nil, eventNumber: 0, clickCount: 1,
                pressure: type == .leftMouseUp ? 0 : 1))
            NSApp.postEvent(event, atStart: false)
        }
        func click(_ x: CGFloat, _ y: CGFloat) async throws {
            try mouse(.leftMouseDown, x, y)
            try mouse(.leftMouseUp, x, y)
            try await Task.sleep(for: .milliseconds(250))
        }
        func shot(_ name: String) throws {
            guard let dir = ProcessInfo.processInfo.environment["YINQI_SEARCH_SHOT_DIR"] else { return }
            let rep = try XCTUnwrap(host.bitmapImageRepForCachingDisplay(in: host.bounds))
            host.cacheDisplay(in: host.bounds, to: rep)
            try XCTUnwrap(rep.representation(using: .png, properties: [:])).write(to: URL(fileURLWithPath: dir + "/" + name + ".png"))
        }
        window.setContentSize(NSSize(width: 968, height: 640))
        try await Task.sleep(for: .milliseconds(300))
        try shot("compact")
        window.setContentSize(NSSize(width: 1520, height: 880))
        try await Task.sleep(for: .milliseconds(300))
        try shot("wide")
        window.setContentSize(rect.size)
        try await Task.sleep(for: .milliseconds(300))
        try shot("stage")
        try await click(1047, 29)
        XCTAssertTrue(desktop.optionsOpen)
        try shot("playback-menu")
        try await click(948, 138)
        XCTAssertNotNil(store.player.sleepUntil)
        store.player.clearSleepTimer()
        try await click(770, 380)
        XCTAssertFalse(desktop.optionsOpen)
        let original = store.showLyricTranslation
        store.showLyricTranslation = !original
        XCTAssertNotEqual(store.showLyricTranslation, original)
        XCTAssertEqual(store.database.meta("show_lyric_translation"), original ? "0" : "1")
        try await Task.sleep(for: .milliseconds(150))
        try shot("toggled")
        store.showLyricTranslation = original
        XCTAssertEqual(store.showLyricTranslation, original)
        try await Task.sleep(for: .milliseconds(300))
        store.player.seek(to: 87)
        store.player.play()
        try await Task.sleep(for: .milliseconds(600))
        let probe = FrameProbe()
        let link = host.displayLink(target: probe, selector: #selector(FrameProbe.tick))
        link.add(to: .main, forMode: .common)
        defer { link.invalidate() }
        try mouse(.leftMouseDown, 780, 510)
        for i in 1...90 {
            try await Task.sleep(for: .milliseconds(8))
            try mouse(.leftMouseDragged, 780, 510 - CGFloat(i) * 4)
        }
        try mouse(.leftMouseUp, 780, 150)
        let gaps = zip(probe.timestamps, probe.timestamps.dropFirst()).map { ($1 - $0) * 1000 }.sorted()
        if !gaps.isEmpty { print("stage callback ms n/p95/max", gaps.count, gaps[gaps.count * 95 / 100], gaps.last!) }
        try await Task.sleep(for: .milliseconds(350))
        try shot("drag")
        XCTAssertFalse(store.isLyricGestureActive)
        XCTAssertTrue((87...92).contains(store.player.position))
        XCTAssertFalse(gaps.isEmpty)
    }

    func testEscapeWithoutSwiftUIFocus() async throws {
        let store = YinqiStore(database: try LibraryDatabase(), enableNetworkMonitor: false)
        store.player.beginTemporaryQueue()
        store.activateDemoData()
        let desktop = MacDesktopController()
        desktop.browsePanel = "队列"
        desktop.showsStage = true
        let host = StageHost(rootView: MacRootView(store: store, desktop: desktop))
        let rect = NSRect(x: -2500, y: 0, width: 1180, height: 780)
        let window = NSWindow(contentRect: rect, styleMask: [.titled], backing: .buffered, defer: false)
        window.contentView = host
        window.orderFront(nil)
        defer {
            store.player.pause()
            window.orderOut(nil)
            window.contentView = nil
        }
        try await Task.sleep(for: .milliseconds(300))

        if let directory = ProcessInfo.processInfo.environment["YINQI_MOTION_DIR"] {
            try await captureTransition(host, store: store, directory: directory)
        }

        func escape(flags: NSEvent.ModifierFlags = [], repeating: Bool = false) throws {
            let event = try XCTUnwrap(NSEvent.keyEvent(
                with: .keyDown, location: .zero, modifierFlags: flags, timestamp: 0,
                windowNumber: window.windowNumber, context: nil, characters: "\u{1b}",
                charactersIgnoringModifiers: "\u{1b}", isARepeat: repeating, keyCode: 53
            ))
            NSApp.sendEvent(event)
        }
        window.makeFirstResponder(nil)
        try escape(flags: .shift)
        XCTAssertTrue(desktop.showsStage)
        try escape()
        XCTAssertFalse(desktop.showsStage)
        try escape(repeating: true)
        XCTAssertEqual(desktop.browsePanel, "队列")
        try escape()
        XCTAssertEqual(desktop.browsePanel, "")
    }

    func testHakoniwaShortcutsWithoutSwiftUIFocus() async throws {
        let suite = "MacStageShortcutE2E.\(UUID().uuidString)"
        let defaults = UserDefaults(suiteName: suite)!
        defer { defaults.removePersistentDomain(forName: suite) }

        let store = YinqiStore(database: try LibraryDatabase(), enableNetworkMonitor: false)
        store.player.beginTemporaryQueue()
        store.activateDemoData()
        store.player.seek(to: 40)
        store.player.pause()

        let desktop = MacDesktopController(defaults: defaults, autoStartAudioOutput: false)
        desktop.showsStage = false
        desktop.sidebarSelection = .listen
        desktop.browsePanel = ""

        let host = StageHost(rootView: MacRootView(store: store, desktop: desktop))
        let rect = NSRect(x: -2500, y: 0, width: 1180, height: 780)
        let window = NSWindow(contentRect: rect, styleMask: [.titled], backing: .buffered, defer: false)
        window.contentView = host
        window.orderFront(nil)
        defer {
            store.player.pause()
            window.orderOut(nil)
            window.contentView = nil
        }
        try await Task.sleep(for: .milliseconds(300))
        window.makeFirstResponder(nil)

        func press(
            keyCode: UInt16,
            chars: String,
            charsIgnoring: String? = nil,
            flags: NSEvent.ModifierFlags = [],
            repeating: Bool = false
        ) throws {
            let event = try XCTUnwrap(NSEvent.keyEvent(
                with: .keyDown,
                location: .zero,
                modifierFlags: flags,
                timestamp: 0,
                windowNumber: window.windowNumber,
                context: nil,
                characters: chars,
                charactersIgnoringModifiers: charsIgnoring ?? chars,
                isARepeat: repeating,
                keyCode: keyCode
            ))
            NSApp.sendEvent(event)
        }

        // 1. Seek ±5s via `[` and `]` (including CJK IME punctuation fallback & repeat)
        try press(keyCode: 30, chars: "]")
        XCTAssertEqual(store.player.position, 45, accuracy: 0.5)
        try press(keyCode: 30, chars: "」", repeating: true)
        XCTAssertEqual(store.player.position, 50, accuracy: 0.5)
        try press(keyCode: 33, chars: "「")
        XCTAssertEqual(store.player.position, 45, accuracy: 0.5)

        // 2. Browse mode `L` (lyrics panel), `Q` (queue panel), `T` (translation toggle)
        try press(keyCode: 37, chars: "l")
        XCTAssertEqual(desktop.browsePanel, "歌词")
        try press(keyCode: 37, chars: "l")
        XCTAssertEqual(desktop.browsePanel, "")
        try press(keyCode: 12, chars: "q")
        XCTAssertEqual(desktop.browsePanel, "队列")
        try press(keyCode: 12, chars: "q")
        XCTAssertEqual(desktop.browsePanel, "")

        let initialSub = store.showLyricTranslation
        try press(keyCode: 17, chars: "t")
        XCTAssertEqual(store.showLyricTranslation, !initialSub)
        try press(keyCode: 17, chars: "t")
        XCTAssertEqual(store.showLyricTranslation, initialSub)

        // 3. `/` search & `1`..`9` sidebar page switching
        let beforeFocusToken = desktop.searchFocusToken
        try press(keyCode: 44, chars: "/")
        XCTAssertEqual(desktop.sidebarSelection, .search)
        XCTAssertEqual(desktop.searchFocusToken, beforeFocusToken + 1)

        try press(keyCode: 25, chars: "9")
        XCTAssertEqual(desktop.sidebarSelection, .gallery)
        try press(keyCode: 19, chars: "2")
        XCTAssertEqual(desktop.sidebarSelection, .discover)
        try press(keyCode: 18, chars: "1")
        XCTAssertEqual(desktop.sidebarSelection, .listen)

        // 4. `?` shortcuts cheatsheet (including Chinese IME `？`) & Esc dismiss
        try press(keyCode: 44, chars: "？", charsIgnoring: "？", flags: [.shift])
        XCTAssertTrue(desktop.showsShortcutsSheet)
        try press(keyCode: 53, chars: "\u{1b}")
        XCTAssertFalse(desktop.showsShortcutsSheet)

        // 5. Custom rebinding works live (`music.queue`: `q` -> `b`)
        if case .failure(let err) = desktop.shortcuts.setChord("b", for: .musicQueue) {
            XCTFail("Expected valid rebind to succeed, got: \(err)")
        }
        try press(keyCode: 12, chars: "q")
        XCTAssertEqual(desktop.browsePanel, "")
        try press(keyCode: 11, chars: "b")
        XCTAssertEqual(desktop.browsePanel, "队列")
        desktop.shortcuts.resetAll()
        desktop.browsePanel = ""

        // 6. Art Stage single-key shortcuts work WITHOUT SwiftUI focus (`,`, `.`, `V`, `H`, `S`, `L`, `Q`)
        desktop.stagePanel = "曲绘"
        desktop.showStagePanel = true
        desktop.showsStage = true
        try await Task.sleep(for: .milliseconds(250))
        window.makeFirstResponder(nil)

        let beforeToken = desktop.artStageShortcutToken
        try press(keyCode: 43, chars: ",")
        XCTAssertEqual(desktop.artStageShortcutToken, beforeToken + 1)
        XCTAssertEqual(desktop.artStageShortcutCommand, .stepArt(-1))

        try press(keyCode: 47, chars: ".")
        XCTAssertEqual(desktop.artStageShortcutCommand, .stepArt(1))

        try press(keyCode: 9, chars: "v")
        XCTAssertEqual(desktop.artStageShortcutCommand, .cyclePosture)

        try press(keyCode: 4, chars: "h")
        XCTAssertEqual(desktop.artStageShortcutCommand, .toggleZen)

        try press(keyCode: 1, chars: "s")
        XCTAssertEqual(desktop.artStageShortcutCommand, .flipLyricSide)

        try press(keyCode: 37, chars: "l")
        XCTAssertEqual(desktop.artStageShortcutCommand, .toggleStageLyrics)

        // Queue drawer toggle opens and closes cleanly on repeated `Q`
        try press(keyCode: 12, chars: "q")
        try await Task.sleep(for: .milliseconds(120))
        XCTAssertTrue(desktop.isArtQueueDrawerOpen)
        try press(keyCode: 12, chars: "q")
        try await Task.sleep(for: .milliseconds(120))
        XCTAssertFalse(desktop.isArtQueueDrawerOpen)

        // 7. QuickLook fixed shortcuts (`←`, `→`, `P`, `⌫`, `⇧⌫`) route through bridge when QuickLook open
        desktop.isArtQuickLookOpen = true
        let beforeQL = desktop.quickLookShortcutToken
        try press(keyCode: 123, chars: "")
        XCTAssertEqual(desktop.quickLookShortcutToken, beforeQL + 1)
        XCTAssertEqual(desktop.quickLookShortcutCommand, .step(-1))
        try press(keyCode: 35, chars: "p")
        XCTAssertEqual(desktop.quickLookShortcutCommand, .toggleCoverPin)
        try press(keyCode: 51, chars: "\u{7f}")
        XCTAssertEqual(desktop.quickLookShortcutCommand, .archiveCurrent)
        try press(keyCode: 51, chars: "\u{7f}", flags: [.shift])
        XCTAssertEqual(desktop.quickLookShortcutCommand, .requestDeleteCurrent)
        desktop.isArtQuickLookOpen = false

        // 8. Text field responder blocks bare shortcuts and Esc resigns focus cleanly
        let field = NSTextField(frame: NSRect(x: 0, y: 0, width: 120, height: 24))
        host.addSubview(field)
        window.makeFirstResponder(field)
        let tokenBeforeTyping = desktop.artStageShortcutToken
        try press(keyCode: 9, chars: "v")
        XCTAssertEqual(desktop.artStageShortcutToken, tokenBeforeTyping)
        try press(keyCode: 53, chars: "\u{1b}")
        XCTAssertFalse(MacKeyboardShortcutPolicy.isTextInputResponder(window.firstResponder))
        field.removeFromSuperview()

        // Optional visual verification snapshots (when YINQI_VERIFY_SHOTS_DIR is provided)
        if let dir = ProcessInfo.processInfo.environment["YINQI_VERIFY_SHOTS_DIR"], !dir.isEmpty {
            try FileManager.default.createDirectory(atPath: dir, withIntermediateDirectories: true)
            func saveShot(_ view: NSView, name: String) throws {
                view.layoutSubtreeIfNeeded()
                let rep = try XCTUnwrap(view.bitmapImageRepForCachingDisplay(in: view.bounds))
                view.cacheDisplay(in: view.bounds, to: rep)
                let data = try XCTUnwrap(rep.representation(using: .png, properties: [:]))
                try data.write(to: URL(fileURLWithPath: dir).appendingPathComponent("\(name).png"))
            }

            // 1. Shortcuts cheatsheet overlay (`?`)
            desktop.showsStage = false
            desktop.showsShortcutsSheet = true
            try await Task.sleep(for: .milliseconds(250))
            try saveShot(host, name: "01-shortcuts-cheatsheet")
            desktop.showsShortcutsSheet = false

            // 2. Settings -> 快捷键 tab
            desktop.settingsTab = .shortcuts
            let settingsHost = NSHostingView(rootView: MacSettingsView(store: store, desktop: desktop).frame(width: 560, height: 580))
            let settingsWin = NSWindow(contentRect: NSRect(x: -2500, y: 0, width: 560, height: 580), styleMask: [.titled], backing: .buffered, defer: false)
            settingsWin.contentView = settingsHost
            settingsWin.orderFront(nil)
            try await Task.sleep(for: .milliseconds(250))
            try saveShot(settingsHost, name: "02-settings-shortcuts")
            settingsWin.orderOut(nil)
            settingsWin.contentView = nil

            // 3. Presets sub-view (画面参数与预设) with mobile-synced default_outfit + ref_mode visible
            store.songArtSettings = SongArtSettingsResponse(defaultOutfit: "lounge")
            await store.loadSongArtVisualPresets(force: true)
            _ = await store.updateSongArtVisualPresetDraft(
                SongArtVisualPresetParams(outfit: "lounge", socks: "barefoot", shoes: "barefoot", refMode: "none"),
                note: "低马尾"
            )
            let song = store.player.current ?? Song(id: "demo-1", title: "Demo", artist: "Artist", album: "Album", duration: 180, suffix: "flac", bitRate: 900, coverArt: nil, artistId: nil, albumId: nil, track: 1, year: 2026, starred: false, size: nil, playCount: 0)
            let presetsView = MacArtDrawDrawer(
                store: store,
                song: song,
                works: [],
                inheritedStyle: nil,
                initialSection: .lens,
                onOpenRulesDone: nil,
                onDismiss: {}
            )
            .padding(16)
            .background(Color(red: 20 / 255, green: 19 / 255, blue: 18 / 255))
            .environment(\.colorScheme, .dark)
            let presetsHost = NSHostingView(rootView: presetsView)
            let presetsWin = NSWindow(contentRect: NSRect(x: -2500, y: 0, width: 560, height: 600), styleMask: [.titled], backing: .buffered, defer: false)
            presetsWin.contentView = presetsHost
            presetsWin.orderFront(nil)
            try await Task.sleep(for: .milliseconds(300))
            try saveShot(presetsHost, name: "03-mac-presets-panel")
            presetsWin.orderOut(nil)
            presetsWin.contentView = nil

            // 4. Rules drawer (默认规则) with mobile-synced controls
            let rulesView = MacArtRulesDrawer(store: store, onOpenPresets: {}, onBack: {})
                .padding(16)
                .frame(width: 500)
                .background(Color(red: 20 / 255, green: 19 / 255, blue: 18 / 255))
                .environment(\.colorScheme, .dark)
            let rulesHost = NSHostingView(rootView: rulesView)
            let rulesWin = NSWindow(contentRect: NSRect(x: -2500, y: 0, width: 520, height: 560), styleMask: [.titled], backing: .buffered, defer: false)
            rulesWin.contentView = rulesHost
            rulesWin.orderFront(nil)
            try await Task.sleep(for: .milliseconds(300))
            try saveShot(rulesHost, name: "04-mac-rules-drawer")
            rulesWin.orderOut(nil)
            rulesWin.contentView = nil
        }
    }

    // TEST_RUNNER_YINQI_MOTION_DIR points to an existing local directory for frame-by-frame review.
    private func captureTransition(_ host: NSView, store: YinqiStore, directory: String) async throws {
        let player = store.player
        var frames: [(String, NSBitmapImageRep)] = []
        func frame(_ name: String, rect: NSRect? = nil) throws {
            let area = rect ?? host.bounds
            let image = try XCTUnwrap(host.bitmapImageRepForCachingDisplay(in: area))
            host.cacheDisplay(in: area, to: image)
            frames.append((name, image))
        }
        player.play()
        try await Task.sleep(for: .milliseconds(700))
        XCTAssertTrue(player.isPlaying)
        try frame("start")
        let deadline = Date().addingTimeInterval(6)
        while player.interpolatedPosition() < 87.8 && Date() < deadline {
            try await Task.sleep(for: .milliseconds(30))
        }
        for i in 0..<13 {
            try frame("line-\(i)-\(Int(player.interpolatedPosition() * 1000))",
                      rect: NSRect(x: 596, y: 0, width: 200, height: 780))
            try await Task.sleep(for: .milliseconds(25))
        }
        try frame("end")
        player.pause()
        try await Task.sleep(for: .milliseconds(700))
        try frame("pause")
        try await Task.sleep(for: .milliseconds(650))
        try frame("still")
        if let cover = NSImage(contentsOfFile: directory + "/cover.png") {
            player.setDemoArtwork(cover)
            try await Task.sleep(for: .milliseconds(1100))
            try frame("cover-rest")
            player.play()
            try await Task.sleep(for: .seconds(2))
            try frame("cover-moving")
            player.pause()
        }
        host.window?.setContentSize(NSSize(width: 860, height: 620))
        player.seek(to: 27)
        try await Task.sleep(for: .milliseconds(650))
        try frame("narrow")
        player.seek(to: 61)
        try await Task.sleep(for: .milliseconds(600))
        try frame("short")
        player.seek(to: 27)
        try await Task.sleep(for: .milliseconds(600))
        try frame("back")

        let window = try XCTUnwrap(host.window)
        func mouse(_ type: NSEvent.EventType, y: CGFloat) throws {
            let event = try XCTUnwrap(NSEvent.mouseEvent(
                with: type, location: NSPoint(x: 540, y: y), modifierFlags: [],
                timestamp: ProcessInfo.processInfo.systemUptime, windowNumber: window.windowNumber,
                context: nil, eventNumber: 0, clickCount: 1, pressure: type == .leftMouseUp ? 0 : 1
            ))
            NSApp.postEvent(event, atStart: false)
        }
        // Dragging the next line must not seek when the mouse is released.
        let nextLineY: CGFloat = 180
        try mouse(.leftMouseDown, y: nextLineY)
        for y in stride(from: 20, through: 180, by: 20) {
            try await Task.sleep(for: .milliseconds(22))
            try mouse(.leftMouseDragged, y: nextLineY + CGFloat(y))
        }
        try await Task.sleep(for: .milliseconds(120))
        try mouse(.leftMouseUp, y: nextLineY + 180)
        try await Task.sleep(for: .milliseconds(600))
        XCTAssertEqual(player.position, 27, accuracy: 0.1)
        try frame("browse")
        try await Task.sleep(for: .milliseconds(4300))
        try frame("reading")
        try await Task.sleep(for: .seconds(4))
        try frame("resume")
        try mouse(.leftMouseDown, y: nextLineY)
        try await Task.sleep(for: .milliseconds(60))
        try mouse(.leftMouseUp, y: nextLineY)
        try await Task.sleep(for: .milliseconds(700))
        XCTAssertEqual(player.position, 33, accuracy: 0.1)
        try frame("tap")
        player.seek(to: 46)
        try await Task.sleep(for: .milliseconds(750))
        try frame("interlude")
        let id = try XCTUnwrap(player.current?.id)
        let phrase = "いつか見た夢の続きを今でも探している僕らは"
        let wrapped = LyricLinePayload(t: 44000, text: phrase + "…", sub: "跨行扫光", d: 5000, duet: nil, w: [
            LyricWord(offsetMS: 0, durationMS: 4000, text: phrase),
            LyricWord(offsetMS: 4000, durationMS: 1000, text: "…")
        ])
        store.applyLyrics(LyricsDocument(synced: true, lines: [wrapped], from: nil, cid: nil, hidden: false, offsetMS: 0, note: nil), for: id)
        try await Task.sleep(for: .milliseconds(500))
        try frame("wrap-half")
        player.seek(to: 47.5)
        try await Task.sleep(for: .milliseconds(500))
        try frame("wrap-tail")
        store.applyLyrics(LyricsDocument(synced: false, lines: [], from: nil, cid: nil, hidden: false, offsetMS: 0, note: nil), for: id)
        try await Task.sleep(for: .milliseconds(350))
        try frame("empty")
        for (name, image) in frames {
            let url = URL(fileURLWithPath: directory).appendingPathComponent(name + ".png")
            try XCTUnwrap(image.representation(using: .png, properties: [:])).write(to: url)
        }
    }
    #endif

    func testCommandPaletteDismissesFirstOnGoBackAndUnifiedSearchRenders() async throws {
        let desktop = MacDesktopController()
        desktop.stagePanel = "歌词"
        desktop.showsStage = true
        desktop.showsCommandPalette = true
        var stack: [MacDetailRoute] = [.album(id: "a1")]

        XCTAssertTrue(desktop.goBack(detailStack: &stack))
        XCTAssertFalse(desktop.showsCommandPalette, "Escape should close ⌘K command palette first without closing the player stage")
        XCTAssertTrue(desktop.showsStage)
        XCTAssertEqual(stack.count, 1)

        let store = YinqiStore(database: try LibraryDatabase(), enableNetworkMonitor: false)
        store.activateDemoData()
        let state = MacSearchState()
        state.onlineTracks = [
            Song(id: "online:netease:1", title: "アイドル", artist: "YOASOBI", album: "IDOL", duration: 213, provider: "netease")
        ]
        state.onlineState = .complete
        let host = NSHostingView(rootView:
            MacSearchView(
                query: .constant("花"),
                domain: .constant("all"),
                focusToken: 0,
                store: store,
                searchState: state,
                onNavigate: { _ in }
            )
            .frame(width: 920, height: 680)
        )
        let window = NSWindow(contentRect: NSRect(x: -2400, y: 0, width: 920, height: 680), styleMask: [.titled], backing: .buffered, defer: false)
        window.contentView = host
        window.orderFront(nil)
        defer {
            window.orderOut(nil)
            window.contentView = nil
        }
        try await Task.sleep(for: .milliseconds(200))
        let image = try XCTUnwrap(host.bitmapImageRepForCachingDisplay(in: host.bounds))
        host.cacheDisplay(in: host.bounds, to: image)
        XCTAssertGreaterThan(image.pixelsWide, 800)
    }

    func testMacArtMasonryLayoutsAndComponents() async throws {
        // 1. Adaptive column count & shortest-column packing invariants
        XCTAssertEqual(MacMasonryGeometry.columnCount(forWidth: 420), 2)
        XCTAssertEqual(MacMasonryGeometry.columnCount(forWidth: 740), 3)
        XCTAssertEqual(MacMasonryGeometry.columnCount(forWidth: 960), 4)
        XCTAssertEqual(MacMasonryGeometry.columnCount(forWidth: 1400), 5)

        let ratios: [CGFloat] = [1.5, 0.65, 1.5, 1.77, 0.72, 1.33, 0.56, 1.6]
        let geom = MacMasonryGeometry.compute(aspectRatios: ratios, containerWidth: 920, spacing: 10)
        XCTAssertEqual(geom.columns, 4)
        XCTAssertEqual(geom.placements.count, ratios.count)
        XCTAssertGreaterThan(geom.contentHeight, 200)
        for i in 0..<geom.placements.count {
            for j in (i + 1)..<geom.placements.count {
                XCTAssertFalse(geom.placements[i].frame.intersects(geom.placements[j].frame), "Masonry tiles must never overlap")
            }
        }

        // 2. Adaptive preview sizing bounds
        let compactSize = MacArtPreview.adaptivePreviewSize(containerSize: CGSize(width: 800, height: 600))
        XCTAssertGreaterThanOrEqual(compactSize.width, 700)
        XCTAssertGreaterThanOrEqual(compactSize.height, 520)
        let largeSize = MacArtPreview.adaptivePreviewSize(containerSize: CGSize(width: 2560, height: 1440))
        XCTAssertLessThanOrEqual(largeSize.width, 1240)
        XCTAssertLessThanOrEqual(largeSize.height, 860)

        // 3. Visual snapshot renders of all 3 stage layouts, vertical lyrics, storyboard & feedback
        let store = YinqiStore(database: try LibraryDatabase(), enableNetworkMonitor: false)
        store.activateDemoData()
        defer { store.player.pause() }
        let song = try XCTUnwrap(store.player.current)
        let desktop = MacDesktopController()
        desktop.stagePanel = "歌词"
        desktop.showsStage = true
        desktop.stagePanel = "曲绘"
        store.currentSongArtSongID = song.id

        let file = FileManager.default.temporaryDirectory.appendingPathComponent("mac-art-stage-verify-\(UUID().uuidString).png")
        defer { try? FileManager.default.removeItem(at: file) }
        let artImg = PlatformGraphics.renderImage(size: CGSize(width: 1536, height: 1024)) { cg in
            let colors = [
                NSColor(calibratedRed: 0.14, green: 0.18, blue: 0.34, alpha: 1).cgColor,
                NSColor(calibratedRed: 0.78, green: 0.48, blue: 0.34, alpha: 1).cgColor
            ] as CFArray
            if let grad = CGGradient(colorsSpace: CGColorSpaceCreateDeviceRGB(), colors: colors, locations: [0, 1]) {
                cg.drawLinearGradient(grad, start: CGPoint(x: 0, y: 1024), end: CGPoint(x: 1536, y: 0), options: [])
            }
            cg.setFillColor(NSColor(calibratedRed: 0.98, green: 0.88, blue: 0.68, alpha: 0.92).cgColor)
            cg.fillEllipse(in: CGRect(x: 340, y: 420, width: 220, height: 220))
        }
        try XCTUnwrap(artImg.pngDataCompat()).write(to: file)
        let sampleArt = SongArtImage(
            imageId: 901,
            url: file.absoluteString,
            width: 1536,
            height: 1024,
            orientation: "landscape",
            styleLabel: "胶片水彩",
            rating: 5,
            starred: true,
            styleKey: "film"
        )
        store.currentLandscapeSongArtImages = [sampleArt]
        store.currentLandscapeSongArtCoverID = sampleArt.id

        store.preferredArtPresentationLayout = .cinema
        store.preferredArtLyricStyle = .caption
        try await capture(MacArtStage(store: store, desktop: desktop, song: song).environment(\.colorScheme, .dark), "stage-cinema")

        store.preferredArtPresentationLayout = .gallery
        try await capture(MacArtStage(store: store, desktop: desktop, song: song).environment(\.colorScheme, .dark), "stage-gallery")

        store.preferredArtPresentationLayout = .split
        try await capture(MacArtStage(store: store, desktop: desktop, song: song).environment(\.colorScheme, .dark), "stage-split")

        store.preferredArtPresentationLayout = .cinema
        store.preferredArtLyricStyle = .vertical
        try await capture(MacArtStage(store: store, desktop: desktop, song: song).environment(\.colorScheme, .dark), "stage-vertical")

        store.currentLandscapeSongArtImages = []
        try await capture(MacArtStage(store: store, desktop: desktop, song: song).environment(\.colorScheme, .dark), "stage-empty")

        _ = await store.createSongArtStory(for: song, narrativeMode: .film, note: "黄昏分镜", orientation: .landscape)
        try await capture(MacStoryboardSheet(song: song, store: store), "storyboard")

        try await capture(
            MacArtFeedbackSheet(
                store: store,
                imageID: sampleArt.id,
                songID: song.id,
                title: song.title,
                subtitle: "胶片水彩",
                imagePath: sampleArt.url,
                initialRating: 5,
                initialTasteTags: ["画风绝", "光影氛围佳"],
                initialDefects: []
            ),
            "feedback"
        )
    }

    func testHakoniwaArtStageDrawersQuickLookAndFormSelection() async throws {
        // 1. SongArtFormSelection & art_form / form_rotation decoding parity
        let json = Data(#"{"subject":"song","style":"auto","style_fixed":"film","art_form":"cinema","form_rotation":{"enabled":true,"pool":["cinema","time","detail"],"stars":["cinema"]}}"#.utf8)
        let decoded = try JSONDecoder().decode(SongArtSettingsResponse.self, from: json)
        XCTAssertEqual(decoded.artForm, "cinema")
        XCTAssertTrue(decoded.formRotation.enabled)
        XCTAssertEqual(decoded.formRotation.pool, ["cinema", "time", "detail"])
        XCTAssertEqual(SongArtFormSelection.from(settings: decoded).displayLabel, "轮换 · 3 种")
        XCTAssertEqual(SongArtFormSelection(artForm: "interpret", formRotation: .init(enabled: false)).displayLabel, "随歌")
        XCTAssertEqual(SongArtFormSelection(artForm: "shadow", formRotation: .init(enabled: false)).displayLabel, "指定 · 光影剪影")

        // 1b. SongArtImage & SongArtGalleryItem form_label + creation_params decoding
        let imgJSON = Data(#"{"image_id":77,"url":"/api/atelier/images/77/image","width":1536,"height":1024,"orientation":"landscape","style_label":"色粉斑驳点彩","form_label":"轮换 → 电影定格","creation_params":[{"key":"form","label":"曲绘模式","value":"轮换 → 电影定格"},{"key":"style","label":"画风","value":"色粉斑驳点彩"},{"key":"look.outfit","label":"服装","value":"日常私服"}]}"#.utf8)
        let decodedImg = try JSONDecoder().decode(SongArtImage.self, from: imgJSON)
        XCTAssertEqual(decodedImg.formLabel, "轮换 → 电影定格")
        XCTAssertEqual(decodedImg.displayCreationParams.count, 3)
        XCTAssertEqual(decodedImg.displayCreationParams.last?.label, "服装")
        XCTAssertEqual(decodedImg.displayCreationParams.last?.value, "日常私服")

        let galJSON = Data(#"{"image_id":78,"song_id":"s1","title":"Within a Dream","artist":"Liella!","album":"DAISUKI FULL POWER","url":"/u","style_label":"色粉斑驳点彩","form_label":"经典插画","starred":true,"creation_params":[{"key":"form","label":"曲绘模式","value":"经典插画"}]}"#.utf8)
        let decodedGal = try JSONDecoder().decode(SongArtGalleryItem.self, from: galJSON)
        XCTAssertEqual(decodedGal.formLabel, "经典插画")
        XCTAssertEqual(decodedGal.asSongArtImage.formLabel, "经典插画")
        XCTAssertEqual(decodedGal.asSongArtImage.displayCreationParams.first?.value, "经典插画")

        // 2. Art-matched serif vs sans typography & Kana detection
        XCTAssertTrue(MacArtStage.isSerifArtStyle(styleKey: "oil"))
        XCTAssertTrue(MacArtStage.isSerifArtStyle(styleKey: "shinhanga"))
        XCTAssertFalse(MacArtStage.isSerifArtStyle(styleKey: "film"))
        XCTAssertFalse(MacArtStage.isSerifArtStyle(styleKey: "cel90s"))
        XCTAssertTrue(MacArtStage.hasKana("夜に駆ける"))
        XCTAssertFalse(MacArtStage.hasKana("星屑之夜"))

        // 3. Progressive Escape dismissal inside Hakoniwa art stage
        let desktop = MacDesktopController()
        var stack: [MacDetailRoute] = []
        desktop.stagePanel = "曲绘"
        desktop.showsStage = true
        desktop.hasActiveArtOverlay = true
        let tokenBefore = desktop.dismissArtOverlayToken
        XCTAssertTrue(desktop.goBack(detailStack: &stack))
        XCTAssertEqual(desktop.dismissArtOverlayToken, tokenBefore + 1)
        XCTAssertTrue(desktop.showsStage, "First Escape should dismiss open art drawer/lightbox before closing stage")
        desktop.hasActiveArtOverlay = false
        XCTAssertTrue(desktop.goBack(detailStack: &stack))
        XCTAssertFalse(desktop.showsStage)

        // 4. Visual snapshot verification of Hakoniwa-style Stage + See/Draw/Idea drawers + Quick Look
        let store = YinqiStore(database: try LibraryDatabase(), enableNetworkMonitor: false)
        store.activateDemoData()
        defer { store.player.pause() }
        let song = try XCTUnwrap(store.player.current)
        store.currentSongArtSongID = song.id

        let file = FileManager.default.temporaryDirectory.appendingPathComponent("hakoniwa-art-verify-\(UUID().uuidString).png")
        defer { try? FileManager.default.removeItem(at: file) }
        let artImg = PlatformGraphics.renderImage(size: CGSize(width: 1536, height: 1024)) { cg in
            let colors = [
                NSColor(calibratedRed: 0.11, green: 0.17, blue: 0.30, alpha: 1).cgColor,
                NSColor(calibratedRed: 0.85, green: 0.56, blue: 0.38, alpha: 1).cgColor
            ] as CFArray
            if let grad = CGGradient(colorsSpace: CGColorSpaceCreateDeviceRGB(), colors: colors, locations: [0, 1]) {
                cg.drawLinearGradient(grad, start: CGPoint(x: 0, y: 1024), end: CGPoint(x: 1536, y: 0), options: [])
            }
            cg.setFillColor(NSColor(calibratedRed: 0.99, green: 0.91, blue: 0.72, alpha: 0.92).cgColor)
            cg.fillEllipse(in: CGRect(x: 920, y: 460, width: 240, height: 240))
        }
        try XCTUnwrap(artImg.pngDataCompat()).write(to: file)
        let art1 = SongArtImage(
            imageId: 911, url: file.absoluteString, width: 1536, height: 1024,
            orientation: "landscape", styleLabel: "胶片水彩", rating: 5,
            tasteTags: ["画风绝", "光影氛围佳"], starred: true, styleKey: "film", isCover: true, formLabel: "电影一帧"
        )
        let art2 = SongArtImage(
            imageId: 912, url: file.absoluteString, width: 1536, height: 1024,
            orientation: "landscape", styleLabel: "柔润古典油彩", rating: 4,
            starred: true, styleKey: "oil", formLabel: "时间叠影"
        )
        store.currentLandscapeSongArtImages = [art1, art2]
        store.currentLandscapeSongArtCoverID = art1.id

        let stageDesktop = MacDesktopController()
        stageDesktop.stagePanel = "曲绘"
        stageDesktop.showsStage = true
        store.preferredArtPresentationLayout = .cinema
        store.preferredArtLyricStyle = .caption
        try await capture(MacArtStage(store: store, desktop: stageDesktop, song: song).environment(\.colorScheme, .dark), "hakoniwa-stage")

        let seeDesktop = MacDesktopController()
        seeDesktop.openArtStage(store: store, drawer: .see)
        try await capture(MacArtStage(store: store, desktop: seeDesktop, song: song).environment(\.colorScheme, .dark), "hakoniwa-see")

        let drawDesktop = MacDesktopController()
        drawDesktop.openArtStage(store: store, drawer: .draw(inheritedStyleKey: nil, inheritedStyleLabel: nil))
        try await capture(MacArtStage(store: store, desktop: drawDesktop, song: song).environment(\.colorScheme, .dark), "hakoniwa-draw")

        let ideaDesktop = MacDesktopController()
        ideaDesktop.openArtStage(store: store, drawer: .idea(sourceImageID: art1.id))
        try await capture(MacArtStage(store: store, desktop: ideaDesktop, song: song).environment(\.colorScheme, .dark), "hakoniwa-idea")

        try await capture(
            MacArtQuickLookOverlay(
                store: store, song: song, works: [art1, art2],
                selectedID: .constant(art1.id), onDrawMore: { _ in }, onDismiss: {}
            ).environment(\.colorScheme, .dark),
            "hakoniwa-quicklook"
        )
    }

    func testAstraAdversarialContractHitTestLayoutAndContrast() async throws {
        let store = YinqiStore(database: try LibraryDatabase(), enableNetworkMonitor: false)
        store.activateDemoData()
        defer { store.player.pause() }
        let songA = try XCTUnwrap(store.player.current)
        let songB = Song(id: "other-song-b", title: "青空の向こう", artist: "結束バンド", album: "結束バンド", duration: 245)

        // 1. P0-01: Complete `intent` snapshot + grouped `{team: [names]}` `idea_cast` parity with server validators
        let settings = SongArtSettingsResponse(
            subject: "cast",
            style: "preset",
            styleFixed: "film",
            styleCatalog: SongArtStyleFamily.allDefaultCatalog,
            stylePool: [], // intentionally empty to verify non-empty fallback!
            cast: ["kessoku": ["伊地知虹夏"]],
            count: "auto",
            artForm: "cinema",
            formRotation: SongArtFormRotation(enabled: true, pool: ["cinema", "interpret", "time"], stars: ["cinema", "invalid_star"])
        )
        let fullIntent = settings.encodeBatchIntent()
        XCTAssertEqual(fullIntent["subject"] as? String, "cast")
        XCTAssertEqual(fullIntent["cast_count"] as? String, "auto")
        XCTAssertEqual(fullIntent["style"] as? String, "preset")
        XCTAssertEqual(fullIntent["style_fixed"] as? String, "film")
        let pool = try XCTUnwrap(fullIntent["style_pool"] as? [String])
        XCTAssertFalse(pool.isEmpty, "style_pool must NEVER be empty in batch intent")
        XCTAssertEqual(fullIntent["art_form"] as? String, "cinema")
        let rot = try XCTUnwrap(fullIntent["form_rotation"] as? [String: Any])
        XCTAssertEqual(rot["pool"] as? [String], ["cinema", "time"], "interpret must be stripped from form_rotation.pool")
        XCTAssertEqual(rot["stars"] as? [String], ["cinema"], "stars outside pool must be stripped")
        XCTAssertEqual(fullIntent["moment"] as? Bool, false)

        // subject == "cast" with empty cast must cleanly fall back to "song"
        let emptyCastSettings = SongArtSettingsResponse(subject: "cast", cast: nil)
        XCTAssertEqual(emptyCastSettings.encodeBatchIntent()["subject"] as? String, "song")

        // idea_cast grouped dict format (1..3 unique roles)
        let roles = [
            SongArtLineupRole(team: "kessoku", name: "伊地知虹夏"),
            SongArtLineupRole(team: "kessoku", name: "伊地知虹夏"), // duplicate
            SongArtLineupRole(team: "kessoku", name: "後藤ひとり"),
            SongArtLineupRole(team: "mygo", name: "高松燈"),
            SongArtLineupRole(team: "togenashi", name: "井芹仁菜") // 4th role capped at 3
        ]
        let grouped = try XCTUnwrap(MusicHTTP.groupedIdeaCast(from: roles))
        XCTAssertEqual(grouped["kessoku"], ["伊地知虹夏", "後藤ひとり"])
        XCTAssertEqual(grouped["mygo"], ["高松燈"])
        XCTAssertNil(grouped["togenashi"], "idea_cast must cap at 3 roles")

        let payload = MusicHTTP.makeSongArtBatchPayload(
            song: songA,
            subjects: ["mix"],
            styles: ["film"],
            count: 1,
            ideaCast: grouped,
            intent: fullIntent,
            lookSnapshot: ["params": SongArtVisualPresetParams.allAuto.toPayload(), "note": "柔和逆光"]
        )
        XCTAssertNotNil(payload["idea_cast"] as? [String: [String]])
        XCTAssertNotNil(payload["intent"] as? [String: Any])
        XCTAssertNotNil(payload["look_snapshot"] as? [String: Any])
        // Optionally dump JSON payloads for live Python validator verification
        if let dumpPath = ProcessInfo.processInfo.environment["YINQI_CONTRACT_DUMP_PATH"] {
            let cases: [[String: Any]] = [
                // Case 1: Single draw with full intent
                MusicHTTP.makeSongArtBatchPayload(song: songA, subjects: ["song"], styles: ["auto"], count: 1, intent: settings.encodeBatchIntent(subjectOverride: "song", styleOverride: "auto")),
                // Case 2: 3-draw rotating styles
                MusicHTTP.makeSongArtBatchPayload(song: songA, subjects: ["song"], styles: ["rotate"], stylePool: ["film", "bonnard", "pencil"], count: 3, intent: settings.encodeBatchIntent(subjectOverride: "song", styleOverride: "rotate", stylePoolOverride: ["film", "bonnard", "pencil"])),
                // Case 3: 9-draw classic form
                MusicHTTP.makeSongArtBatchPayload(song: songA, subjects: ["scenery"], styles: ["film"], count: 9, intent: settings.encodeBatchIntent(subjectOverride: "scenery", styleOverride: "preset", styleFixedOverride: "film", artFormOverride: "classic", formRotationOverride: SongArtFormRotation(enabled: false))),
                // Case 4: Style-inheritance + look_snapshot
                payload,
                // Case 5: Idea draw with single-team roles
                MusicHTTP.makeSongArtBatchPayload(song: songA, subjects: ["cast"], styles: ["bonnard"], count: 1, ideaCast: MusicHTTP.groupedIdeaCast(from: [SongArtLineupRole(team: "kessoku", name: "伊地知虹夏")])),
                // Case 6: Angle variation with cross-team roles
                MusicHTTP.makeSongArtBatchPayload(song: songA, subjects: ["mix"], styles: ["pencil"], count: 1, ideaCast: grouped)
            ]
            let data = try JSONSerialization.data(withJSONObject: cases, options: [.prettyPrinted])
            try data.write(to: URL(fileURLWithPath: dumpPath))
        }

        // 2. P0-02: Top bar buttons must NOT be blocked by MacWindowDragStrip in art stage
        let hitDesktop = MacDesktopController()
        hitDesktop.stagePanel = "曲绘"
        hitDesktop.showStagePanel = true
        hitDesktop.showsStage = true
        let hitView = MacNowPlayingStageView(
            store: store,
            desktop: hitDesktop,
            song: songA,
            onNavigate: { _ in },
            onClose: {}
        )
        let host = NSHostingView(rootView: hitView)
        let window = NSWindow(
            contentRect: NSRect(x: -2400, y: 0, width: 1280, height: 800),
            styleMask: [.titled],
            backing: .buffered,
            defer: false
        )
        window.contentView = host
        window.orderFront(nil)
        defer {
            window.orderOut(nil)
            window.contentView = nil
        }
        try await Task.sleep(for: .milliseconds(350))
        // `NSView.hitTest(_:)` takes a point in `superview` coordinates; convert from host's own top-left coordinate space!
        func hitAtTopOffset(x: CGFloat, yFromTop: CGFloat) -> NSView? {
            let localY = host.isFlipped ? yFromTop : (host.bounds.height - yFromTop)
            let pointInSuperview = host.convert(NSPoint(x: x, y: localY), to: host.superview)
            return host.hitTest(pointInSuperview)
        }
        let topLeftHit = hitAtTopOffset(x: 48, yFromTop: 24)
        let topRightHit = hitAtTopOffset(x: 1210, yFromTop: 24)
        let topCenterHit = hitAtTopOffset(x: 520, yFromTop: 24)
        XCTAssertFalse(topLeftHit is MacWindowDragStrip.DragView, "Left top button (< 曲库) must not be blocked by DragView")
        XCTAssertFalse(topRightHit is MacWindowDragStrip.DragView, "Right top button (静赏) must not be blocked by DragView")
        XCTAssertTrue(topCenterHit is MacWindowDragStrip.DragView, "Empty top center gap should still drag window (got \(String(describing: topCenterHit)))")

        // 3. P1-06: Per-song queue & error isolation (non-playing song B does not leak song A's error or hide its own queue)
        store.currentSongArtSongID = songA.id
        store.currentSongArtRecentError = "歌曲A失败"
        store.songArtRecentErrorBySong[songA.id] = "歌曲A失败"
        let itemB = SongArtQueueItem(id: "opt-b1", clientToken: "opt-b1", kind: "storyboarding", songId: songB.id, label: "胶片水彩 · 3 张", count: 3, state: "storyboarding", orientation: "landscape")
        store.pushOptimisticQueueItem(itemB, forSongID: songB.id)
        XCTAssertEqual(store.queueItems(forSongID: songB.id).count, 1)
        XCTAssertNil(store.recentArtError(forSongID: songB.id))
        XCTAssertEqual(store.recentArtError(forSongID: songA.id), "歌曲A失败")

        // 4. P1-08: Narrow 860pt responsive Vinyl Pod compact trigger + screenshot capture
        XCTAssertTrue(MacArtStage.podIsCompact(forWidth: 860))
        XCTAssertTrue(MacArtStage.podIsCompact(forWidth: 979))
        XCTAssertFalse(MacArtStage.podIsCompact(forWidth: 980))
        XCTAssertFalse(MacArtStage.podIsCompact(forWidth: 1280))

        // 5. P1-09: Bright-sky scrim adaptation & Vertical lyric zero-truncation on >45 char line
        XCTAssertGreaterThanOrEqual(MacArtStage.lyricScrimOpacities(forZoneLuma: 0.80).inner, 0.60)
        XCTAssertLessThan(MacArtStage.lyricScrimOpacities(forZoneLuma: 0.25).inner, 0.35)
        let longLine = "君の知らない物語を夜空の星にそっと浮かべて遠くまで届くように歌い続けているんだよ"
        let vLayout = MacArtVerticalText.layoutColumns(for: longLine, fontSize: 23, maxHeight: 360)
        let renderedCharCount = vLayout.columns.reduce(0) { $0 + $1.count }
        XCTAssertEqual(renderedCharCount, longLine.count, "Vertical lyric layout must NEVER silently drop characters")

        // 6. Visual capture of narrow 860x620 stage & bright-sky contrast stage
        let brightFile = FileManager.default.temporaryDirectory.appendingPathComponent("hakoniwa-bright-\(UUID().uuidString).png")
        defer { try? FileManager.default.removeItem(at: brightFile) }
        let brightImg = PlatformGraphics.renderImage(size: CGSize(width: 1536, height: 1024)) { cg in
            let colors = [
                NSColor(calibratedRed: 0.96, green: 0.95, blue: 0.88, alpha: 1).cgColor,
                NSColor(calibratedRed: 0.86, green: 0.91, blue: 0.96, alpha: 1).cgColor
            ] as CFArray
            if let grad = CGGradient(colorsSpace: CGColorSpaceCreateDeviceRGB(), colors: colors, locations: [0, 1]) {
                cg.drawLinearGradient(grad, start: CGPoint(x: 0, y: 1024), end: CGPoint(x: 1536, y: 0), options: [])
            }
        }
        try XCTUnwrap(brightImg.pngDataCompat()).write(to: brightFile)
        let brightArt = SongArtImage(
            imageId: 991, url: brightFile.absoluteString, width: 1536, height: 1024,
            orientation: "landscape", styleLabel: "透明水彩", rating: 5, starred: true, styleKey: "watercolor",
            isCover: true, formLabel: "电影一帧", ideaCast: ["kessoku": ["伊地知虹夏", "後藤ひとり"]]
        )
        store.currentLandscapeSongArtImages = [brightArt]
        store.currentLandscapeSongArtCoverID = brightArt.id
        store.preferredArtPresentationLayout = .cinema
        store.preferredArtLyricStyle = .caption

        try await capture(
            MacArtStage(store: store, desktop: hitDesktop, song: songA).environment(\.colorScheme, .dark),
            "hakoniwa-bright-sky",
            size: CGSize(width: 1280, height: 800)
        )
        try await capture(
            MacArtStage(store: store, desktop: hitDesktop, song: songA).environment(\.colorScheme, .dark),
            "hakoniwa-narrow-860",
            size: CGSize(width: 860, height: 620)
        )
    }

    func testCastSelectionLogicAndRealArtworkV3Snapshots() async throws {
        // 1. Regression guard for Swift Dictionary `dict[k] = nil` deletion bug on `[String: [String]?]`!
        let r1 = SongArtCastCatalog.toggleUnit("kessoku", in: [:], currentSubject: "song")
        XCTAssertTrue(r1.cast.keys.contains("kessoku"), "Clicking a team MUST insert key with nil value (whole team), NEVER delete it!")
        XCTAssertNil(r1.cast["kessoku"] ?? ["unexpected"])
        XCTAssertEqual(r1.subject, "cast")
        XCTAssertTrue(SongArtCastCatalog.isMemberPicked(team: "kessoku", name: "伊地知虹夏", in: r1.cast))

        // Multi-team & `mix` preservation
        let r2 = SongArtCastCatalog.toggleUnit("mygo", in: r1.cast, currentSubject: "mix")
        XCTAssertEqual(Set(r2.cast.keys), ["kessoku", "mygo"])
        XCTAssertEqual(r2.subject, "mix", "Adding a team while in mix mode must preserve mix")

        // Toggling a selected team removes it cleanly; removing last returns to `song`
        let r3 = SongArtCastCatalog.toggleUnit("kessoku", in: r1.cast, currentSubject: "cast")
        XCTAssertTrue(r3.cast.isEmpty)
        XCTAssertEqual(r3.subject, "song")

        // Member toggle from whole-team splits to remaining members, re-toggling collapses back to whole-team nil
        let kessokuMembers = ["後藤ひとり", "伊地知虹夏", "山田リョウ", "喜多郁代"]
        let m1 = SongArtCastCatalog.toggleMember(
            team: "kessoku", name: "伊地知虹夏", allMembers: kessokuMembers, in: r1.cast, currentSubject: "cast"
        )
        XCTAssertEqual(m1.cast["kessoku"] ?? nil, ["後藤ひとり", "山田リョウ", "喜多郁代"])
        XCTAssertFalse(SongArtCastCatalog.isMemberPicked(team: "kessoku", name: "伊地知虹夏", in: m1.cast))

        let m2 = SongArtCastCatalog.toggleMember(
            team: "kessoku", name: "伊地知虹夏", allMembers: kessokuMembers, in: m1.cast, currentSubject: "cast"
        )
        XCTAssertTrue(m2.cast.keys.contains("kessoku"))
        XCTAssertNil(m2.cast["kessoku"] ?? ["unexpected"], "Selecting all members should collapse back to whole-team nil")

        // Subunit toggle on & off
        let s1 = SongArtCastCatalog.toggleSubunit(
            team: "muse", members: ["高坂穂乃果", "南ことり", "小泉花陽"], in: [:], currentSubject: "song"
        )
        XCTAssertEqual(s1.cast["muse"] ?? nil, ["高坂穂乃果", "南ことり", "小泉花陽"])
        XCTAssertEqual(s1.subject, "cast")
        let s2 = SongArtCastCatalog.toggleSubunit(
            team: "muse", members: ["高坂穂乃果", "南ことり", "小泉花陽"], in: s1.cast, currentSubject: "cast"
        )
        XCTAssertTrue(s2.cast.isEmpty)
        XCTAssertEqual(s2.subject, "song")

        // Whole-team cast encodes as JSON `{"kessoku": null}` inside batch intent
        let wholeTeamSettings = SongArtSettingsResponse(subject: "cast", cast: r1.cast)
        let wholeTeamIntent = wholeTeamSettings.encodeBatchIntent()
        let encodedCast = try XCTUnwrap(wholeTeamIntent["cast"] as? [String: Any])
        XCTAssertTrue(encodedCast["kessoku"] is NSNull, "Whole-team cast must encode as NSNull() for server JSON null")
        let intentJSON = try JSONSerialization.data(withJSONObject: wholeTeamIntent)
        let intentStr = try XCTUnwrap(String(data: intentJSON, encoding: .utf8))
        XCTAssertTrue(intentStr.contains("\"kessoku\":null"), "JSON intent must contain \"kessoku\":null, got \(intentStr)")

        // 2. Visual snapshot verification over REAL anime song artwork (or fallback gradient if env unset)
        let store = YinqiStore(database: try LibraryDatabase(), enableNetworkMonitor: false)
        store.activateDemoData()
        defer { store.player.pause() }
        let song = try XCTUnwrap(store.player.current)
        store.currentSongArtSongID = song.id

        let realArtEnv = ProcessInfo.processInfo.environment["TEST_RUNNER_YINQI_REAL_ART_PATH"]
            ?? ProcessInfo.processInfo.environment["YINQI_REAL_ART_PATH"]
        let artURL: URL
        var tempArtToRemove: URL? = nil
        if let realArtEnv, FileManager.default.fileExists(atPath: realArtEnv) {
            artURL = URL(fileURLWithPath: realArtEnv)
        } else {
            let tmp = FileManager.default.temporaryDirectory.appendingPathComponent("hakoniwa-v3-art-\(UUID().uuidString).png")
            let img = PlatformGraphics.renderImage(size: CGSize(width: 1536, height: 1024)) { cg in
                let colors = [
                    NSColor(calibratedRed: 0.14, green: 0.18, blue: 0.34, alpha: 1).cgColor,
                    NSColor(calibratedRed: 0.88, green: 0.54, blue: 0.36, alpha: 1).cgColor
                ] as CFArray
                if let grad = CGGradient(colorsSpace: CGColorSpaceCreateDeviceRGB(), colors: colors, locations: [0, 1]) {
                    cg.drawLinearGradient(grad, start: CGPoint(x: 0, y: 1024), end: CGPoint(x: 1536, y: 0), options: [])
                }
            }
            try XCTUnwrap(img.pngDataCompat()).write(to: tmp)
            artURL = tmp
            tempArtToRemove = tmp
        }
        defer {
            if let tempArtToRemove { try? FileManager.default.removeItem(at: tempArtToRemove) }
        }

        let art1 = SongArtImage(
            imageId: 951, url: artURL.absoluteString, width: 1672, height: 941,
            orientation: "landscape", styleLabel: "胶片水彩", rating: 5,
            tasteTags: ["画风绝", "光影氛围佳"], starred: true, styleKey: "film", isCover: true, formLabel: "电影一帧"
        )
        let art2 = SongArtImage(
            imageId: 952, url: artURL.absoluteString, width: 1672, height: 941,
            orientation: "landscape", styleLabel: "柔润古典油彩", rating: 4,
            starred: true, styleKey: "oil", formLabel: "时间叠影"
        )
        store.currentLandscapeSongArtImages = [art1, art2]
        store.currentLandscapeSongArtCoverID = art1.id

        // Populate realistic cast settings: whole-team kessoku + 1 member in mygo + favorite 伊地知虹夏
        var selectedCast: [String: [String]?] = [:]
        selectedCast.updateValue(nil, forKey: "kessoku")
        selectedCast["mygo"] = ["高松燈", "千早愛音"]
        store.songArtSettings = SongArtSettingsResponse(
            subject: "mix",
            style: "preset",
            styleFixed: "film",
            styleCatalog: SongArtStyleFamily.allDefaultCatalog,
            favoriteStyles: ["film", "watercolor", "oil"],
            castCatalog: .fallbackDemo,
            cast: selectedCast,
            count: "auto",
            favorites: ["伊地知虹夏", "高松燈"],
            artForm: "cinema",
            formRotation: .default
        )
        // Push an active queue item so we also verify the live spinner & queue strip on Draw Main!
        store.pushOptimisticQueueItem(
            SongArtQueueItem(id: "q-v3", clientToken: "q-v3", kind: "drawing", songId: song.id, label: "胶片水彩 · 3 张", count: 3, state: "drawing", orientation: "landscape"),
            forSongID: song.id
        )

        let bgImage = NSImage(contentsOf: artURL)
        @ViewBuilder
        func stagedDrawer<D: View>(_ drawer: D) -> some View {
            ZStack(alignment: .bottomTrailing) {
                if let bgImage {
                    Image(nsImage: bgImage)
                        .resizable()
                        .scaledToFill()
                        .frame(width: 1280, height: 800)
                        .clipped()
                }
                RadialGradient(
                    stops: [
                        .init(color: Color(red: 12 / 255, green: 10 / 255, blue: 14 / 255).opacity(0.93), location: 0.0),
                        .init(color: Color(red: 12 / 255, green: 10 / 255, blue: 14 / 255).opacity(0.78), location: 0.46),
                        .init(color: Color(red: 12 / 255, green: 10 / 255, blue: 14 / 255).opacity(0.38), location: 0.72),
                        .init(color: .clear, location: 1.0)
                    ],
                    center: UnitPoint(x: 0.94, y: 0.76),
                    startRadius: 40,
                    endRadius: 960
                )
                drawer
                    .padding(.trailing, 22)
                    .padding(.bottom, 96)
            }
            .frame(width: 1280, height: 800)
            .environment(\.colorScheme, .dark)
        }

        // Snapshot A: 画谁 (collapsed work wall with kessoku whole-team + mygo 2人 selected)
        try await capture(
            stagedDrawer(
                MacArtDrawDrawer(
                    store: store, song: song, works: [art1, art2],
                    inheritedStyle: nil, initialSection: .cast,
                    onOpenRulesDone: nil, onDismiss: {}
                )
            ),
            "v3-cast-collapsed",
            size: CGSize(width: 1280, height: 800)
        )

        // Snapshot B: 画谁 (kessoku expanded showing member pills, amber selection, heart favorites)
        try await capture(
            stagedDrawer(
                MacArtDrawDrawer(
                    store: store, song: song, works: [art1, art2],
                    inheritedStyle: nil, initialSection: .cast,
                    initialExpandedTeamKey: "kessoku",
                    onOpenRulesDone: nil, onDismiss: {}
                )
            ),
            "v3-cast-expanded",
            size: CGSize(width: 1280, height: 800)
        )

        // Snapshot C: 模式 (13 Hakoniwa miniature gradient composition swatches)
        try await capture(
            stagedDrawer(
                MacArtDrawDrawer(
                    store: store, song: song, works: [art1, art2],
                    inheritedStyle: nil, initialSection: .form,
                    onOpenRulesDone: nil, onDismiss: {}
                )
            ),
            "v3-form-swatches",
            size: CGSize(width: 1280, height: 800)
        )

        // Snapshot D: Full Stage + 画曲绘 main drawer (with active queue spinner + bottom Vinyl Pod clearance!)
        let drawDesktop = MacDesktopController()
        drawDesktop.openArtStage(store: store, drawer: .draw(inheritedStyleKey: nil, inheritedStyleLabel: nil))
        try await capture(
            MacArtStage(store: store, desktop: drawDesktop, song: song).environment(\.colorScheme, .dark),
            "v3-draw-main",
            size: CGSize(width: 1280, height: 800)
        )

        // Snapshot E: Full Stage + 看图 filmstrip over real artwork
        let seeDesktop = MacDesktopController()
        seeDesktop.openArtStage(store: store, drawer: .see)
        try await capture(
            MacArtStage(store: store, desktop: seeDesktop, song: song).environment(\.colorScheme, .dark),
            "v3-stage-see"
        )

        // Snapshot F: Narrow 860x620 stage over real artwork
        let narrowDesktop = MacDesktopController()
        narrowDesktop.stagePanel = "曲绘"
        narrowDesktop.showsStage = true
        try await capture(
            MacArtStage(store: store, desktop: narrowDesktop, song: song).environment(\.colorScheme, .dark),
            "v3-narrow-860",
            size: CGSize(width: 860, height: 620)
        )
    }

    func testRealIllustrationStoryStagesDarkBrightAndStoryboard() async throws {
        let store = YinqiStore(database: try LibraryDatabase(), enableNetworkMonitor: false)
        store.activateDemoData()
        defer { store.player.pause() }
        let song = try XCTUnwrap(store.player.current)
        store.currentSongArtSongID = song.id
        store.preferredArtPresentationLayout = .cinema
        store.preferredArtLyricStyle = .caption
        store.showLyricTranslation = true
        store.player.seek(to: 80.0) // 「花鳥風月 移りゆく季節の中で」

        let realArtDir = ProcessInfo.processInfo.environment["TEST_RUNNER_YINQI_REAL_ART_DIR"]
            ?? ProcessInfo.processInfo.environment["YINQI_REAL_ART_DIR"]
        let tmpDir = FileManager.default.temporaryDirectory.appendingPathComponent("yinqi-mac-real-art-\(UUID().uuidString)")
        try FileManager.default.createDirectory(at: tmpDir, withIntermediateDirectories: true)
        defer { try? FileManager.default.removeItem(at: tmpDir) }

        func artURL(realName: String, fallbackTop: NSColor, fallbackBottom: NSColor) throws -> URL {
            if let realArtDir {
                let candidate = URL(fileURLWithPath: realArtDir).appendingPathComponent(realName)
                if FileManager.default.fileExists(atPath: candidate.path) {
                    return candidate
                }
            }
            let img = PlatformGraphics.renderImage(size: CGSize(width: 1600, height: 900)) { cg in
                let colors = [fallbackTop.cgColor, fallbackBottom.cgColor] as CFArray
                if let grad = CGGradient(colorsSpace: CGColorSpaceCreateDeviceRGB(), colors: colors, locations: [0, 1]) {
                    cg.drawLinearGradient(grad, start: .zero, end: CGPoint(x: 0, y: 900), options: [])
                }
            }
            let out = tmpDir.appendingPathComponent(realName)
            try XCTUnwrap(img.pngDataCompat()).write(to: out)
            return out
        }

        let duskURL = try artURL(realName: "scene_01_dusk_rooftop.png", fallbackTop: .systemIndigo, fallbackBottom: .systemOrange)
        let nightURL = try artURL(realName: "scene_02_night_lofi.png", fallbackTop: .black, fallbackBottom: .darkGray)
        let brightURL = try artURL(realName: "scene_04_bright_greenhouse.png", fallbackTop: .white, fallbackBottom: .lightGray)

        let story = SongArtStory(
            id: 9401,
            songId: song.id,
            title: song.title,
            artist: song.artist,
            orientation: "landscape",
            narrativeMode: .film,
            narrativeLabel: "短篇电影",
            styleKey: "film",
            storyTitle: "花鳥風月 · 实图故事",
            logline: "黄昏天台、晴日玻璃温室与深夜唱片房的三幕横屏实景插画",
            sceneCount: 4,
            durationMs: 306_000,
            anchorImageId: 94011,
            status: .partial,
            readyCount: 3,
            scenes: [
                SongArtStoryScene(id: 1, sceneNo: 1, summary: "第一幕 · 黄昏天台逆光音箱", imageId: 94011, url: duskURL.absoluteString, thumbUrl: duskURL.absoluteString, status: .ready),
                SongArtStoryScene(id: 2, sceneNo: 2, summary: "第二幕 · 晴日玻璃温室（亮图高对比检查）", imageId: 94012, url: brightURL.absoluteString, thumbUrl: brightURL.absoluteString, status: .ready),
                SongArtStoryScene(id: 3, sceneNo: 3, summary: "第三幕生成超时，可单独重试", status: .failed, error: "生图网关短暂超时"),
                SongArtStoryScene(id: 4, sceneNo: 4, summary: "第四幕 · 深夜唱片房微光", imageId: 94014, url: nightURL.absoluteString, thumbUrl: nightURL.absoluteString, status: .ready)
            ]
        )
        let failedStory = SongArtStory(
            id: 9402,
            songId: song.id,
            title: song.title,
            artist: song.artist,
            orientation: "landscape",
            narrativeMode: .film,
            narrativeLabel: "短篇电影",
            styleKey: "watercolor",
            storyTitle: "导演超时失败样本",
            sceneCount: 4,
            durationMs: 306_000,
            status: .failed,
            error: "导演文字模型响应超时，未生成分镜",
            userNote: "保留的创作补充说明",
            readyCount: 0,
            scenes: []
        )

        store.demoStoriesBySong[song.id] = [story, failedStory]
        store.applySongArtStories([story, failedStory], forSongID: song.id, orientation: .landscape)
        XCTAssertNil(store.activeStory(forLandscape: true), "Story must NOT auto-enter on load")
        store.selectActiveStory(story.id, forSong: song.id)
        XCTAssertEqual(store.activeStory(forLandscape: true)?.id, story.id)

        let desktop = MacDesktopController()
        desktop.stagePanel = "曲绘"
        desktop.showsStage = true
        let stageSize = CGSize(width: 1280, height: 800)
        let host = NSHostingView(rootView:
            MacArtStage(store: store, desktop: desktop, song: song)
                .environment(\.colorScheme, .dark)
                .frame(width: stageSize.width, height: stageSize.height)
        )
        let window = NSWindow(
            contentRect: NSRect(x: -2600, y: 0, width: stageSize.width + 20, height: stageSize.height + 20),
            styleMask: [.titled],
            backing: .buffered,
            defer: false
        )
        window.contentView = host
        window.orderFront(nil)
        defer {
            window.orderOut(nil)
            window.contentView = nil
        }

        func snapHost(_ name: String) throws {
            let image = try XCTUnwrap(host.bitmapImageRepForCachingDisplay(in: host.bounds))
            host.cacheDisplay(in: host.bounds, to: image)
            XCTAssertGreaterThan(image.pixelsWide, 1000)
            if let dir = ProcessInfo.processInfo.environment["TEST_RUNNER_YINQI_SEARCH_SHOT_DIR"]
                ?? ProcessInfo.processInfo.environment["YINQI_SEARCH_SHOT_DIR"] {
                try XCTUnwrap(image.representation(using: .png, properties: [:]))
                    .write(to: URL(fileURLWithPath: dir).appendingPathComponent(name + ".png"))
            }
        }

        // 1. Scene 1 (Dusk rooftop real illustration)
        try await Task.sleep(for: .milliseconds(900))
        try snapHost("mac-real-story-dark")

        // 2. Step to Scene 2 (Bright greenhouse real illustration) via desktop.artStep
        let posBeforeStep = store.player.position
        desktop.artStep += 1
        try await Task.sleep(for: .milliseconds(900))
        XCTAssertEqual(store.player.position, posBeforeStep, accuracy: 0.05)
        try snapHost("mac-real-story-bright")

        // 3. Storyboard Sheet (partial story with real art thumbnails + 1 failed scene)
        try await capture(
            MacStoryboardSheet(song: song, store: store, initialStoryID: story.id, onJumpToScene: { _, _ in })
                .environment(\.colorScheme, .dark),
            "mac-real-storyboard-partial",
            size: CGSize(width: 780, height: 640)
        )

        // 4. Storyboard Sheet (empty failed story with retry CTA & preserved error)
        store.selectActiveStory(failedStory.id, forSong: song.id)
        try await capture(
            MacStoryboardSheet(song: song, store: store, initialStoryID: failedStory.id, onJumpToScene: { _, _ in })
                .environment(\.colorScheme, .light),
            "mac-real-storyboard-failed",
            size: CGSize(width: 780, height: 640)
        )

        // 5. Manual exit story mode preserves playback position
        let posBeforeExit = store.player.position
        store.selectActiveStory(nil, forSong: song.id)
        XCTAssertNil(store.activeStory(forLandscape: true))
        XCTAssertEqual(store.player.position, posBeforeExit, accuracy: 0.05)
    }
}
#endif
