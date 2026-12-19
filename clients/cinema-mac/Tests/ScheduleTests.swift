import Foundation
import XCTest
@testable import CinemaMac

private let weekly = """
{"ok":true,"emby_synced":true,"subs_synced":true,
 "days":[{"id":1,"label":"周一","items":[{"bgm_id":1,"name":"夜航","name_jp":"夜の旅","score":"8.5","cover":"a.png"}]},
         {"id":2,"label":"周二","items":[{"bgm_id":1,"name":"夜航"}]}],
 "following":[{"name":"冬日","subscribed":true}]}
"""

private final class ScheduleStub: URLProtocol {
    static let lock = NSLock()
    private static var responses: [(Int, String)] = []
    private static var requests: [String] = []
    static var paths: [String] { lock.withLock { requests } }

    static func prepare(_ replies: [(Int, String)]) {
        lock.withLock { responses = replies; requests = [] }
    }

    override class func canInit(with request: URLRequest) -> Bool { true }
    override class func canonicalRequest(for request: URLRequest) -> URLRequest { request }
    override func startLoading() {
        let url = request.url!
        let (status, body) = Self.lock.withLock {
            Self.requests.append(url.lastPathComponent + (url.query.map { "?" + $0 } ?? ""))
            return Self.responses.isEmpty ? (500, "{}") : Self.responses.removeFirst()
        }
        let response = HTTPURLResponse(url: url, statusCode: status, httpVersion: nil, headerFields: nil)!
        client?.urlProtocol(self, didReceive: response, cacheStoragePolicy: .notAllowed)
        client?.urlProtocol(self, didLoad: Data(body.utf8))
        client?.urlProtocolDidFinishLoading(self)
    }
    override func stopLoading() {}
}

final class ScheduleTests: XCTestCase {
    let server = "http://127.0.0.1:39061"
    let user = CinemaMe(name: "viewer")
    let cache = CinemaScheduleCache(file: URL.temporaryDirectory.appending(path: UUID().uuidString))

    override func tearDown() {
        cache.clear()
        super.tearDown()
    }

    @MainActor private func makeStore() throws -> CinemaStore {
        let store = CinemaStore(loadAccount: false)
        let configuration = URLSessionConfiguration.ephemeral
        configuration.protocolClasses = [ScheduleStub.self]
        store.client = try CinemaClient(server: server, key: "", sessionToken: nil,
                                        session: URLSession(configuration: configuration))
        store.me = user
        store.scheduleCache = cache
        store.activeSection = .schedule
        return store
    }

    func testFreshnessRequiresSameDayAndLessThanSixHours() throws {
        var calendar = Calendar(identifier: .gregorian)
        calendar.timeZone = try XCTUnwrap(TimeZone(identifier: "Asia/Tokyo"))
        let midnight = calendar.startOfDay(for: Date())
        XCTAssertTrue(CinemaScheduleCache.isFresh(midnight, now: midnight + 21599, calendar: calendar))
        XCTAssertFalse(CinemaScheduleCache.isFresh(midnight, now: midnight + 21600, calendar: calendar))
        XCTAssertFalse(CinemaScheduleCache.isFresh(midnight - 1, now: midnight, calendar: calendar))
        XCTAssertFalse(CinemaScheduleCache.isFresh(midnight + 1, now: midnight, calendar: calendar))
    }

    func testSnapshotIsolationAndExpiry() throws {
        let data = try CinemaJSON.decode(CinemaScheduleResponse.self, from: Data(weekly.utf8))
        let now = Date()
        cache.save(data, server: server, user: user, fetchedAt: now)
        XCTAssertEqual(cache.load(server: server, user: user, now: now)?.data, data)
        XCTAssertNil(cache.load(server: server + "/other", user: user, now: now))
        XCTAssertNil(cache.load(server: server, user: CinemaMe(name: "someone"), now: now))
        XCTAssertNil(cache.load(server: server, user: user, now: now + 8 * 86400))
        try Data("bad json".utf8).write(to: cache.file)
        XCTAssertNil(cache.load(server: server, user: user, now: now))
    }

    @MainActor func testColdStartCoalescesAndSubscriptionSurvivesRelaunch() async throws {
        ScheduleStub.prepare([(200, weekly), (200, #"{"ok":true,"status":"following","message":"已追番"}"#)])
        let first = try makeStore()
        let task = try XCTUnwrap(first.ensureScheduleLoaded())
        first.ensureScheduleLoaded()
        first.ensureScheduleLoaded(forceRefresh: true)
        await task.value
        let item = try XCTUnwrap(first.schedule?.days.first?.items.first)
        let originalDate = first.scheduleLoadedAt
        let title = ExploreTitle(kind: .anime, id: try XCTUnwrap(item.bgmId), title: item.name,
                                 seasons: [.init(number: 1, count: 12, date: "", ongoing: true)],
                                 tmdbId: 888, targetKind: "tv")
        await first.discovery.perform("save", item: title, number: 1, store: first)
        await first.discovery.perform("follow", item: title, number: 2, store: first)
        XCTAssertEqual(ScheduleStub.paths, ["schedule"])
        await first.discovery.perform("follow", item: title, number: 1, store: first)
        await first.discovery.perform("follow", item: title, number: 1, store: first)
        let relaunched = try makeStore()
        XCTAssertNil(relaunched.ensureScheduleLoaded())
        XCTAssertEqual(relaunched.scheduleLoadedAt, originalDate)
        XCTAssertEqual(relaunched.schedule?.following.first?.name, item.name)
        XCTAssertTrue(relaunched.schedule?.days.allSatisfy { $0.items.first?.subscribed == true } == true)
        XCTAssertEqual(ScheduleStub.paths, ["schedule", "1"])
    }

    @MainActor func testDiscoverySourcesCacheAndPagination() async throws {
        let store = try makeStore()
        let shelf = store.discovery.explore
        let movie = #"{"kind":"movie","id":1,"title":"夜","score":8.4}"#
        let second = #"{"kind":"movie","id":3,"title":"雪"}"#
        let anime = #"{"kind":"anime","id":2,"title":"星","score":7.7}"#
        ScheduleStub.prepare([(200, #"{"items":[\#(movie),\#(movie),\#(anime)],"more":true}"#),
                              (200, #"{"items":[\#(movie),\#(second)],"more":false}"#),
                              (200, #"{"items":[\#(anime)],"more":false}"#)])
        await shelf.load(store.client)
        await shelf.load(store.client)
        XCTAssertNil(shelf.items.first?.scoreLabel)
        XCTAssertNil(shelf.items.first?.ratingCount)
        await shelf.load(store.client, next: true)
        XCTAssertEqual(shelf.items.map(\.id), [1, 3])
        XCTAssertTrue(ScheduleStub.paths.last?.contains("page=2") == true)
        shelf.filter = ExploreFilter(kind: .anime, rated: true, year: 2006, quarter: 2, query: "A+B")
        await shelf.load(store.client)
        XCTAssertEqual(shelf.items.first?.scoreLabel, "★ 7.7")
        XCTAssertTrue(ScheduleStub.paths.last?.contains("year=2006&quarter=2&page=1&q=A%2BB") == true)
        shelf.filter = ExploreFilter()
        await shelf.load(store.client)
        XCTAssertEqual(shelf.items.map(\.id), [1, 3])
        XCTAssertEqual(ScheduleStub.paths.count, 3)
    }

    func testLanguageKeepsCompatibleAnimeFilters() {
        var filter = ExploreFilter(kind: .anime, genre: "喜剧", country: "JP", decade: 2010)
        filter.changeAnimationSource(language: "ja", movie: false)
        XCTAssertEqual(filter.genre, "35")
        filter.changeAnimationSource(language: "ja", movie: true)
        XCTAssertEqual(filter.genre, "35")
        XCTAssertEqual(filter.source, .movie)
        filter.changeAnimationSource(language: "", movie: true)
        XCTAssertEqual(filter.genre, "喜剧")
        XCTAssertEqual(filter.country, "JP")
        XCTAssertEqual(filter.decade, 2010)
    }

    @MainActor func testFilteredShelfLoadsProgressivelyAndContinuesAfterFailure() async throws {
        let store = try makeStore()
        let shelf = store.discovery.explore
        shelf.filter = ExploreFilter(genre: "28", country: "HK", language: "cn", decade: 1990)
        func page(_ id: Int, _ more: Bool = true) -> (Int,String) {
            (200, #"{"items":[{"kind":"movie","id":\#(id),"title":"夜"}],"more":\#(more)}"#)
        }
        ScheduleStub.prepare([page(1),page(2),page(3),(502,"{}"),page(4),page(5,false)])
        await shelf.start(store.client)
        XCTAssertEqual(shelf.items.map(\.id), [1,2,3])
        await shelf.nearEnd(3, client: store.client)
        XCTAssertEqual(shelf.items.count, 3)
        XCTAssertNotNil(shelf.error)
        await shelf.retry(store.client)
        XCTAssertEqual(shelf.items.map(\.id), [1,2,3,4,5])
        XCTAssertFalse(shelf.more)
        XCTAssertTrue(ScheduleStub.paths.allSatisfy { $0.contains("genre=28&country=HK&language=cn&decade=1990") })
        let filter = ExploreFilter(kind: .anime, language: "ja")
        XCTAssertTrue(filter.path(2, fresh: false).contains("kind=tv"))
        XCTAssertTrue(filter.path(2, fresh: false).contains("animation=1"))
    }

    @MainActor func testUncertainSaveDoesNotSubmitAgainOrSwitchVersion() async throws {
        let store = try makeStore()
        ScheduleStub.prepare([(502, "{}")])
        let item = ExploreTitle(kind: .movie, id: 8, title: "冬日", tmdbId: 8, targetKind: "movie")
        await store.discovery.perform("save", item: item, number: 0, store: store)
        await store.discovery.perform("save", item: item, number: 0, store: store)
        XCTAssertEqual(ScheduleStub.paths, ["8"])
        XCTAssertEqual(store.discovery.receipts["movie/8/0"]?.status, "unconfirmed")
        XCTAssertFalse(ExploreSeason(number: 1, count: 2, date: "", existing: [1, 3]).complete)
        XCTAssertTrue(ExploreSeason(number: 1, count: 2, date: "", existing: [2, 1]).complete)
        XCTAssertFalse(ExploreSeason(number: 1, count: 2, date: "", existing: [1, 2], ongoing: true).complete)
    }

    @MainActor func testStaleAppearsBeforeNetworkAndSurvivesPartialFailure() async throws {
        let data = try CinemaJSON.decode(CinemaScheduleResponse.self, from: Data(weekly.utf8))
        cache.save(data, server: server, user: user, fetchedAt: Date() - 86400)
        let partial = weekly.replacingOccurrences(of: "\"subs_synced\":true", with: "\"subs_synced\":false")
        ScheduleStub.prepare([(200, partial), (200, weekly)])
        let store = try makeStore()
        let task = try XCTUnwrap(store.ensureScheduleLoaded())
        XCTAssertEqual(store.schedule, data)
        XCTAssertFalse(store.canSubscribe)
        await task.value
        XCTAssertEqual(store.schedule, data)
        XCTAssertNotNil(store.scheduleError)
        XCTAssertFalse(store.canSubscribe)
        XCTAssertNil(store.ensureScheduleLoaded())
        await store.refreshCurrentView()
        XCTAssertTrue(store.canSubscribe)
        XCTAssertNil(store.scheduleError)
        XCTAssertEqual(ScheduleStub.paths, ["schedule", "schedule?refresh=1"])
    }

    @MainActor func testUnavailableServiceKeepsSnapshotButAccessLossClearsIt() async throws {
        ScheduleStub.prepare([(200, weekly), (503, "{}"), (503, "{}"), (403, "{}")])
        let store = try makeStore()
        await store.ensureScheduleLoaded()?.value
        let previous = try XCTUnwrap(store.schedule)
        await store.refreshCurrentView()
        XCTAssertEqual(store.schedule, previous)
        XCTAssertNotNil(store.scheduleError)
        XCTAssertNil(store.ensureScheduleLoaded())
        await store.refreshCurrentView()
        XCTAssertNil(store.schedule)
        XCTAssertFalse(FileManager.default.fileExists(atPath: cache.file.path))
        XCTAssertEqual(ScheduleStub.paths.count, 4)
    }

    @MainActor func testSearchIncludesShowsWithoutAWeekdayAndAvoidsDuplicates() throws {
        let data = try CinemaJSON.decode(CinemaScheduleResponse.self, from: Data(weekly.utf8))
        let items = ScheduleView.searchItems(data)
        XCTAssertEqual(items.map(\.name), ["夜航", "冬日"])
        XCTAssertEqual(items.first?.weekdayLabel, "周一")
        XCTAssertEqual(ScheduleView.filterAndSort(items: items, query: "夜の旅", filter: .all).count, 1)
        XCTAssertTrue(ScheduleView.filterAndSort(items: items, query: "冬日", filter: .unsubscribed).isEmpty)
    }

    @MainActor func testSeriesDetailUpdatesBothUnplayedBadgesWithoutReloadingCalendar() async throws {
        let schedule = #"{"ok":true,"emby_synced":true,"subs_synced":true,"days":[{"id":2,"items":[{"name":"夜航","emby_id":"777","in_library":true,"unplayed":3}]}],"following":[{"name":"夜航","emby_id":"777","in_library":true,"unplayed":3}]}"#
        let detail = #"{"type":"Series","name":"夜航","id":"777","unplayed":0}"#
        ScheduleStub.prepare([(200, schedule), (200, detail)])
        let store = try makeStore()
        await store.ensureScheduleLoaded()?.value
        let originalDate = store.scheduleLoadedAt
        await store.loadDetail(itemID: "777", keepSeason: false)
        let reloaded = try makeStore()
        XCTAssertNil(reloaded.ensureScheduleLoaded())
        XCTAssertEqual(reloaded.schedule?.days.first?.items.first?.unplayed, 0)
        XCTAssertEqual(reloaded.schedule?.following.first?.unplayed, 0)
        XCTAssertEqual(reloaded.scheduleLoadedAt, originalDate)
        XCTAssertEqual(ScheduleStub.paths, ["schedule", "777"])
    }

    @MainActor func testOpeningScheduleLinkDoesNotRestartAuthenticationOrLosePendingRead() async throws {
        let store = try makeStore()
        let initialEpoch = store.authEpoch
        let link = try XCTUnwrap(URL(string: "hkcinema://schedule"))
        store.activeSection = .continueWatching
        ScheduleStub.prepare([(200, weekly)])
        store.handleDeepLink(link)
        await store.restoreSessionIfPossible()
        await store.ensureScheduleLoaded()?.value
        XCTAssertEqual(store.activeSection, .schedule)
        XCTAssertEqual(store.authEpoch, initialEpoch)
        XCTAssertFalse(store.isLoadingSchedule)
        XCTAssertNotNil(store.schedule)
        XCTAssertEqual(ScheduleStub.paths, ["schedule"])
    }

    @MainActor func testColdScheduleLinkSelectsTabWithoutFetchingBeforeSignIn() throws {
        let store = try makeStore()
        store.me = nil
        store.activeSection = .continueWatching
        store.handleDeepLink(try XCTUnwrap(URL(string: "hkcinema://schedule")))
        XCTAssertEqual(store.activeSection, .schedule)
        XCTAssertFalse(store.isLoadingSchedule)
        XCTAssertNil(store.schedule)
    }

    @MainActor func testQueueReceiptSurvivesLeavingAndCanBeCancelled() async throws {
        let store = try makeStore()
        let item = ExploreTitle(kind: .movie, id: 17, title: "星", tmdbId: 17, targetKind: "movie")
        ScheduleStub.prepare([(200, #"{"ok":true,"job_id":57,"status":"queued","message":"已排队"}"#),
                              (200, #"{"ok":true,"jobs":[{"id":57,"status":"waiting","title":"星"}]}"#),
                              (200, #"{"ok":true}"#),
                              (200, #"{"ok":true,"jobs":[{"id":57,"status":"cancelled","title":"星"}]}"#)])
        await store.discovery.perform("save", item: item, number: 0, store: store)
        store.discovery.close()
        await store.discovery.perform("save", item: item, number: 0, store: store)
        await store.loadMediaJobs()
        XCTAssertEqual(store.discovery.receipts["movie/17/0"]?.status, "waiting")
        let job = try XCTUnwrap(store.mediaJobs?.jobs.first)
        await store.stopDiscovery(job)
        XCTAssertEqual(store.discovery.receipts["movie/17/0"]?.stop, false)
        XCTAssertEqual(ScheduleStub.paths, ["17", "jobs?fast=1", "57", "jobs?fast=1"])
    }

    @MainActor func testFirstOpenUsesShelfBeforeNetwork() throws {
        let store = try makeStore()
        let item = ExploreTitle(kind: .anime, id: 501963, title: "第三季", overview: "片单摘要")
        store.discovery.open(item, client: store.client)
        XCTAssertEqual(store.discovery.selected?.overview, "片单摘要")
        XCTAssertNil(store.discovery.details)
        XCTAssertTrue(store.discovery.loading)
        store.discovery.close()
    }

    @MainActor func testReopeningDiscoveryDetailDoesNotWaitForNetwork() async throws {
        let store = try makeStore()
        let item = ExploreTitle(kind: .movie, id: 39, title: "海")
        ScheduleStub.prepare([(200, #"{"id":39,"title":"海","kind":"movie","overview":"简介","tmdb_id":39}"#)])
        store.discovery.open(item, client: store.client)
        for _ in 0..<100 where store.discovery.loading { try await Task.sleep(for: .milliseconds(5)) }
        XCTAssertEqual(store.discovery.details?.overview, "简介")
        store.discovery.close()
        store.discovery.open(item, client: store.client)
        XCTAssertFalse(store.discovery.loading)
        XCTAssertEqual(store.discovery.details?.overview, "简介")
        XCTAssertEqual(ScheduleStub.paths, ["39"])
    }

    @MainActor func testListScoresDoNotRequireDetails() async throws {
        let store = try makeStore()
        let shelf = store.discovery.explore
        let page = #"{"items":[{"kind":"movie","id":603,"title":"黑客帝国","imdb_id":"tt0133093","imdb_score":8.7,"imdb_votes":101,"douban":{"imdb_id":"tt0133093","score":9.1,"votes":82}},{"kind":"movie","id":22,"title":"夜","score":8,"votes":101}],"more":false}"#
        let result = #"{"rows":{"movie:22":{"imdb_id":"tt0000022","imdb_score":7.1,"imdb_votes":222,"douban":{"imdb_id":"tt0000022","score":7.5,"votes":99}}}}"#
        ScheduleStub.prepare([(200, page),(200, result)])
        await shelf.load(store.client)
        XCTAssertEqual(shelf.items.first?.scoreLabel, "IMDb 8.7")
        XCTAssertEqual(shelf.items.first?.douban?.label, "豆瓣 9.1")
        XCTAssertNil(shelf.items.last?.ratingCount)
        shelf.prepareScores(shelf.items, client: try XCTUnwrap(store.client))
        for _ in 0..<100 where shelf.items.last?.imdbId == nil { try await Task.sleep(for: .milliseconds(5)) }
        XCTAssertEqual(shelf.items.last?.scoreLabel, "IMDb 7.1")
        XCTAssertEqual(shelf.items.last?.douban?.votes, 99)
        XCTAssertEqual(ScheduleStub.paths.count, 2)
    }

    @MainActor func testDoubanOnlyShowsVerifiedPair() async throws {
        let store = try makeStore()
        let score = #"{"imdb_id":"tt0903747","score":9.2,"votes":398331,"season":"第一季"}"#
        ScheduleStub.prepare([(200, score), (200, score)])
        for id in ["tt0903747","tt0903747","tt0000001"] {
            await store.discovery.loadDouban(id, client: store.client)
        }
        XCTAssertEqual(store.discovery.douban["tt0903747"]?.label, "豆瓣 9.2 第一季")
        XCTAssertNil(store.discovery.douban["tt0000001"])
        XCTAssertEqual(ScheduleStub.paths.count, 2)
    }

    @MainActor func testIMDbReplacesRatingAndVoteCountTogether() async throws {
        let store = try makeStore()
        let item = ExploreTitle(kind: .movie, id: 603, title: "黑客帝国", score: 8.2, votes: 37)
        ScheduleStub.prepare([(200, #"{"id":603,"title":"黑客帝国","kind":"movie","score":8.2,"votes":37,"imdb_score":8.7,"imdb_votes":2299695}"#)])
        store.discovery.open(item, client: store.client)
        for _ in 0..<100 where store.discovery.loading { try await Task.sleep(for: .milliseconds(5)) }
        XCTAssertEqual(store.discovery.details?.scoreLabel, "IMDb 8.7")
        XCTAssertEqual(store.discovery.rated(item).ratingCount, 2299695)
        XCTAssertEqual(store.discovery.rated(ExploreTitle(kind: .tv, id: 603, title: "剧集")).ratingCount, nil)
        XCTAssertEqual(CinemaScore.label("TMDB 8.2 · IMDb 8.7（2,299,695 人）", rating: 0), "IMDb 8.7（2,299,695 人）")
        XCTAssertEqual(CinemaScore.label("IMDb 7.9 · Bangumi 8.5", rating: 0), "★ 8.5")
    }

    func testScoreLabelKeepsSourceUnlessBangumi() {
        let card = CinemaCard(id: "2", name: "夜航", score: "AniList 87% · Bangumi 7.5", rating: 8.7)
        XCTAssertEqual(card.displayScore, "★ 7.5")
        XCTAssertEqual(card.subtitleLine, "★ 7.5")
        XCTAssertEqual(CinemaScore.label("Bangumi 0 · AniList 73%", rating: 8), "AniList 73%")
        XCTAssertEqual(CinemaScore.label("豆瓣 8.0", rating: 8.5), "豆瓣 8.0")
        XCTAssertNil(CinemaScore.label(nil, rating: 7.8))
        XCTAssertNil(CinemaScore.label("TMDB 8.4", rating: 8.4))
        XCTAssertNil(CinemaScore.label("Bangumi 暂无", rating: 0))
    }
}

extension ScheduleTests {
    @MainActor func testFilmographyNavigation() async throws {
        let store = try makeStore()
        let model = store.discovery
        let movie = ExploreTitle(kind: .movie, id: 1726, title: "钢铁侠")
        let actor = ExplorePerson(id: 3223, name: "小罗伯特·唐尼", role: "演员", image: "")
        model.selected = movie
        model.details = movie
        model.show(actor, anime: false)
        XCTAssertEqual(model.personPath, "api/cinema/discover/person/3223")
        let json = #"{"id":3223,"name":"小罗伯特·唐尼","image":"","bio":"演员、制片人","works":[{"kind":"movie","title":"钢铁侠","id":1726,"roles":["出演"]},{"kind":"tv","id":1726,"title":"剧集","roles":["导演"]}]}"#
        ScheduleStub.prepare([(200,json)])
        let profile = try await model.profile(model.personPath, client: XCTUnwrap(store.client))
        XCTAssertNotEqual(profile.works[0].path, profile.works[1].path)
        model.workFilter = "导演"
        model.visit(profile.works[1], client: store.client)
        XCTAssertEqual(model.selected?.kind, .tv)
        XCTAssertNil(model.person)
        store.popDetail()
        XCTAssertEqual(model.person?.id, 3223)
        XCTAssertEqual(model.workFilter, "导演")
        XCTAssertEqual(model.anchor, profile.works[1].path)
        store.popDetail()
        XCTAssertNil(model.person)
        XCTAssertEqual(model.selected?.kind, .movie)
        model.show(actor, anime: true)
        XCTAssertEqual(model.personPath, "api/cinema/discover/voice/3223")
        model.close()
        XCTAssertNil(model.person)
    }
}

import SwiftUI

extension ScheduleTests {
    @MainActor func testPersonWallRendering() async throws {
        let store = try makeStore()
        let model = store.discovery
        let movie = ExploreTitle(kind: .movie, id: 1726, title: "钢铁侠")
        model.selected = movie
        model.details = movie
        model.show(ExplorePerson(id: 3223, name: "小罗伯特·唐尼", role: "Tony Stark", image: ""), anime: false)
        let json = #"{"id":3223,"name":"小罗伯特·唐尼","image":"","bio":"演员、制片人","works":[{"kind":"movie","title":"钢铁侠","id":1726,"roles":["出演"],"date":"2008","imdb_id":"tt0371746","imdb_score":7.9,"imdb_votes":1000},{"kind":"tv","id":1726,"title":"同情者","roles":["导演"],"date":"2024"}]}"#
        ScheduleStub.prepare([(200,json)])
        let view = NSHostingView(rootView: ExploreDetailView(preview: movie).environment(store).preferredColorScheme(.dark))
        let window = NSWindow(contentRect: NSRect(x: -5000, y: -5000, width: 1100, height: 780), styleMask: [.borderless], backing: .buffered, defer: false)
        window.contentView = view
        window.orderBack(nil)
        defer { window.orderOut(nil) }
        try await Task.sleep(for: .milliseconds(650))
        view.layoutSubtreeIfNeeded()
        XCTAssertEqual(ScheduleStub.paths.first, "3223")
        let bitmap = try XCTUnwrap(view.bitmapImageRepForCachingDisplay(in: view.bounds))
        view.cacheDisplay(in: view.bounds, to: bitmap)
        try bitmap.representation(using: .png, properties: [:])?.write(to: URL(fileURLWithPath: "/tmp/cfilm-wall.png"))
    }
}

extension ScheduleTests {
    @MainActor func testMovieInfo() async throws {
        let json = #"{"kind":"movie","id":21835,"title":"大话西游之大圣娶亲","date":"1995-02-04","minutes":100,"overview":"至尊宝回到五百年前，遇见紫霞仙子。","supplement":{"movie_duration":["95分钟","110分钟(重映版)"],"country":["中国香港","中国大陆"],"pubdate":["1995-02-04(中国香港)","2014-10-24(中国大陆)","2017-04-13(中国大陆重映)"],"language":["粤语"],"subject":"1292213","writer":["刘镇伟"]}}"#
        let work = try CinemaJSON.decode(ExploreTitle.self, from: Data(json.utf8))
        XCTAssertEqual(work.supplement?.movieDuration?.count,2)
        let store = try makeStore()
        store.discovery.selected = work
        store.discovery.details = work
        let view = NSHostingView(rootView: ExploreDetailView(preview: work).environment(store).preferredColorScheme(.dark))
        let window = NSWindow(contentRect: NSRect(x: -5000, y: -5000, width: 1120, height: 860), styleMask: [.borderless], backing: .buffered, defer: false)
        window.contentView = view
        window.orderBack(nil)
        defer { window.orderOut(nil) }
        try await Task.sleep(for: .milliseconds(300))
        view.layoutSubtreeIfNeeded()
        let bitmap = try XCTUnwrap(view.bitmapImageRepForCachingDisplay(in: view.bounds))
        view.cacheDisplay(in: view.bounds, to: bitmap)
        try bitmap.representation(using: .png, properties: [:])?.write(to: URL(fileURLWithPath: "/tmp/film-info.png"))
    }
}
